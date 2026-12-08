"""Pull-автообновление станционного узла АГЗС: подпись Ed25519/HMAC, SHA-256, простой и авто-откат.

К порту RS-232 и контроллеру колонки не обращается: блокировку кнопок на время
установки координирует через атомарный station_edge_update_state.json со службой serve.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from agzs_edge import __version__
from agzs_edge.config import EdgeSettings
from agzs_edge.release_client import (
    _MAX_ARTIFACT_BYTES,  # noqa: F401
    _SameOriginRedirectHandler,  # noqa: F401
    _url_origin,  # noqa: F401
    ReleaseManifest,
    compute_sha256,
    download_release_artifact,
    fetch_release_manifest,
    is_newer_version,
    report_edge_heartbeat,
    resolve_safe_artifact_url,
    verify_sha256,
)
from agzs_edge.release_signing import (
    CANONICAL_VERSION,
    ED25519_PREFIX,
    canonical_release_payload,
    normalize_channel,
    parse_version_tuple,
    sign_release_ed25519,
    sign_release_manifest,
    verify_release_ed25519,
    verify_release_signature,
)
from agzs_edge.storage import EdgeDatabase
from agzs_edge.update_state import (
    UpdateProgressState,
    clear_update_state,
    read_update_state,
    update_state_path,
    write_update_state,
)

logger = logging.getLogger(__name__)

_CURRENT_WHEEL_POINTER = "current_wheel.txt"


@dataclass(frozen=True)
class UpdateResult:
    """Итог запуска проверки или применения обновления на станции."""

    status: str  # up_to_date | update_available | updated | rolled_back | deferred_busy | failed
    current_version: str
    target_version: str
    message: str
    artifact_path: Path | None = None


def _default_installer(wheel_path: Path) -> None:
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-index",
        "--no-build-isolation",
        "--no-deps",
        "--only-binary=:all:",
        "--force-reinstall",
        str(wheel_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=120)


def _default_self_test() -> bool:
    cmd = [sys.executable, "-m", "agzs_edge", "--help"]
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=15)
    return proc.returncode == 0


def _default_restart(restart_cmd: str) -> None:
    if not restart_cmd.strip():
        return
    parts = shlex.split(restart_cmd, posix=(os.name != "nt"))
    subprocess.run(parts, check=True, capture_output=True, text=True, timeout=30)


class EdgeUpdater:
    """Клиент Pull-обновления без прямого доступа к RS-232."""

    def __init__(
        self,
        settings: EdgeSettings,
        db: EdgeDatabase | None = None,
        *,
        current_version: str | None = None,
        manifest_fetcher: Callable[..., ReleaseManifest] | None = None,
        artifact_downloader: Callable[..., Path] | None = None,
        installer_fn: Callable[[Path], None] | None = None,
        self_test_fn: Callable[[], bool] | None = None,
        restart_fn: Callable[[str], None] | None = None,
        heartbeat_fn: Callable[..., bool] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        lock_pumps_fn: Callable[[], None] | None = None,
        unlock_pumps_fn: Callable[[], None] | None = None,
        restart_marker_path: Path | None = None,
    ) -> None:
        self.settings = settings
        self.db = db or EdgeDatabase(settings.db_path, read_only=True)
        self.current_version = (current_version or __version__).strip() or __version__
        self._manifest_fetcher = manifest_fetcher or (
            lambda url, token, **kw: fetch_release_manifest(
                url,
                token,
                allow_insecure_http=self.settings.allow_insecure_http,
                **kw,
            )
        )
        self._artifact_downloader = artifact_downloader or (
            lambda url, dest, **kw: download_release_artifact(
                url,
                dest,
                vps_base_url=self.settings.vps_base_url,
                allow_insecure_http=self.settings.allow_insecure_http,
                **kw,
            )
        )
        self._installer_fn = installer_fn or _default_installer
        self._self_test_fn = self_test_fn or _default_self_test
        self._restart_fn = restart_fn or _default_restart
        self._heartbeat_fn = heartbeat_fn or (
            lambda url, token, **kw: report_edge_heartbeat(
                url,
                token,
                allow_insecure_http=self.settings.allow_insecure_http,
                **kw,
            )
        )
        self._sleep_fn = sleep_fn or time.sleep
        self._lock_pumps_fn = lock_pumps_fn
        self._unlock_pumps_fn = unlock_pumps_fn
        self.restart_marker_path = restart_marker_path

    def _safe_outbox_pending(self) -> int:
        try:
            info = self.db.summary()
            raw = info.get("outbox_pending", 0)
            return int(raw) if isinstance(raw, (int, float)) else 0
        except Exception:
            return 0

    def _safe_active_pumps(self) -> list[int]:
        try:
            return self.db.active_dispensing_pumps()
        except Exception:
            return []

    def _safe_idle_check(self, *, min_quiet_sec: float) -> tuple[bool, str]:
        try:
            return self.db.is_station_idle_for_update(min_quiet_sec=min_quiet_sec)
        except Exception as exc:
            if not self.db.db_path.exists():
                return True, "база ещё не создана"
            return False, f"база недоступна: {exc}"

    def _send_heartbeat(
        self,
        *,
        version: str,
        update_status: str,
        last_error: str | None = None,
    ) -> None:
        with contextlib.suppress(Exception):
            self._heartbeat_fn(
                self.settings.vps_base_url,
                self.settings.device_token,
                station_code=self.settings.station_code,
                station_id=self.settings.station_id,
                current_version=version,
                channel=self.settings.update_channel,
                outbox_pending=self._safe_outbox_pending(),
                active_pumps=len(self._safe_active_pumps()),
                update_status=update_status,
                last_error=last_error,
            )

    def _pointer_path(self) -> Path:
        return self.settings.releases_dir / _CURRENT_WHEEL_POINTER

    def _pointer_sha_path(self) -> Path:
        return self.settings.releases_dir / "current_wheel.sha256"

    def _is_contained_wheel(self, candidate: Path) -> bool:
        """Проверяет, что wheel-файл не симлинк и лежит строго внутри releases_dir."""
        try:
            if candidate.is_symlink() or not candidate.is_file():
                return False
            if candidate.suffix.lower() != ".whl":
                return False
            releases_root = self.settings.releases_dir.resolve()
            resolved = candidate.resolve()
            return resolved.is_relative_to(releases_root)
        except OSError:
            return False

    def _verify_saved_wheel_sha(self, candidate: Path) -> bool:
        sidecar = candidate.with_suffix(candidate.suffix + ".sha256")
        if sidecar.is_file() and not sidecar.is_symlink():
            expected_sha = sidecar.read_text(encoding="utf-8").strip().lower()
            if expected_sha and not verify_sha256(candidate, expected_sha):
                logger.warning("SHA-256 wheel %s не совпадает с sidecar — откат отклонён", candidate)
                return False
        sha_ptr = self._pointer_sha_path()
        ptr = self._pointer_path()
        if (
            sha_ptr.is_file()
            and not sha_ptr.is_symlink()
            and ptr.is_file()
            and not ptr.is_symlink()
            and Path(ptr.read_text(encoding="utf-8").strip()).resolve() == candidate.resolve()
        ):
            expected_sha = sha_ptr.read_text(encoding="utf-8").strip().lower()
            if expected_sha and not verify_sha256(candidate, expected_sha):
                logger.warning("SHA-256 предыдущего wheel %s не совпадает — откат отклонён", candidate)
                return False
        return True

    def _read_previous_wheel(self, *, fallback_path: str = "") -> Path | None:
        if fallback_path:
            fb = Path(fallback_path)
            if self._is_contained_wheel(fb) and self._verify_saved_wheel_sha(fb):
                return fb
        ptr = self._pointer_path()
        if not ptr.is_file() or ptr.is_symlink():
            return None
        raw = ptr.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        candidate = Path(raw)
        if not self._is_contained_wheel(candidate):
            return None
        if not self._verify_saved_wheel_sha(candidate):
            return None
        return candidate

    @staticmethod
    def _atomic_write_text(path: Path, text: str) -> None:
        if path.is_symlink():
            raise ValueError(f"Недопустимый симлинк: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".ptr_", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            tmp_path.replace(path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def _save_current_wheel(self, wheel_path: Path) -> None:
        if not self._is_contained_wheel(wheel_path):
            return
        digest = compute_sha256(wheel_path)
        self._atomic_write_text(self._pointer_path(), str(wheel_path))
        self._atomic_write_text(self._pointer_sha_path(), digest)
        self._atomic_write_text(wheel_path.with_suffix(wheel_path.suffix + ".sha256"), digest)

    def _write_restart_marker(self) -> None:
        if self.restart_marker_path is None:
            return
        self.restart_marker_path.parent.mkdir(parents=True, exist_ok=True)
        self.restart_marker_path.write_text(
            datetime.now(timezone.utc).isoformat() + "\n", encoding="utf-8"
        )

    def _signature_required(self) -> bool:
        return bool(
            self.settings.release_public_key.strip()
            or self.settings.release_signing_key.strip()
            or self.settings.require_release_signature
        )

    def _has_valid_signature(
        self,
        *,
        version: str,
        sha256: str,
        min_version: str | None,
        channel: str,
        artifact_url: str,
        signature: str | None,
    ) -> bool:
        pub_key = self.settings.release_public_key.strip()
        if pub_key:
            return verify_release_ed25519(
                version,
                sha256,
                min_version,
                signature,
                pub_key,
                channel=channel,
                artifact_url=artifact_url,
            )
        hmac_key = self.settings.release_signing_key.strip()
        if hmac_key:
            return verify_release_signature(
                version,
                sha256,
                min_version,
                signature,
                hmac_key,
                channel=channel,
                artifact_url=artifact_url,
            )
        return not self.settings.require_release_signature

    def _write_progress(
        self,
        *,
        phase: str,
        target_version: str,
        channel: str,
        artifact_url: str = "",
        sha256: str = "",
        min_version: str = "",
        signature: str = "",
        artifact_path: str = "",
        previous_wheel: str = "",
        interrupted_count: int = 0,
        buttons_locked: bool = False,
    ) -> None:
        banner_msg = "ОБНОВЛЕНИЕ — КОЛОНКИ НЕДОСТУПНЫ"
        if interrupted_count > 0:
            banner_msg = "ОБНОВЛЕНИЕ — КОЛОНКИ НЕДОСТУПНЫ (возобновление после выключения питания)"
        write_update_state(
            self.settings,
            UpdateProgressState(
                in_progress=True,
                phase=phase,
                current_version=self.current_version,
                target_version=target_version,
                channel=channel,
                message=banner_msg,
                artifact_url=artifact_url,
                sha256=sha256,
                min_version=min_version,
                signature=signature,
                artifact_path=artifact_path,
                previous_wheel=previous_wheel,
                interrupted_count=interrupted_count,
                buttons_locked=buttons_locked,
            ),
        )

    def _cleanup_interrupted(self, interrupted: bool, *, service_restarted: bool = False) -> None:
        if interrupted:
            clear_update_state(self.settings)
            self._unlock_pumps_after_install(service_restarted=service_restarted)

    def _fail_update(
        self,
        err: str,
        *,
        target_version: str | None = None,
        clear_interrupted: bool = False,
    ) -> UpdateResult:
        self._cleanup_interrupted(clear_interrupted)
        self._send_heartbeat(
            version=self.current_version,
            update_status="failed",
            last_error=err,
        )
        return UpdateResult(
            status="failed",
            current_version=self.current_version,
            target_version=target_version or self.current_version,
            message=err,
        )

    def _lock_pumps_before_install(self) -> None:
        if self._lock_pumps_fn is not None:
            try:
                self._lock_pumps_fn()
            except Exception as exc:
                logger.warning("Ошибка блокировки кнопок колонок перед обновлением: %s", exc)
            return
        if self.settings.read_only or not self.settings.lock_buttons_on_update:
            return
        # Апдейтер не открывает COM-порт напрямую: ждёт подтверждения buttons_locked от службы serve.
        wait_budget = max(3.0, self.settings.poll_interval_sec * 4 + self.settings.serial_timeout_sec)
        deadline = time.monotonic() + wait_budget
        while time.monotonic() < deadline:
            state = read_update_state(self.settings)
            if state is not None and state.buttons_locked:
                return
            self._sleep_fn(0.2)

    def _unlock_pumps_after_install(self, *, service_restarted: bool = False) -> None:
        del service_restarted
        if self._unlock_pumps_fn is not None:
            try:
                self._unlock_pumps_fn()
            except Exception as exc:
                logger.warning("Ошибка включения кнопок колонок после обновления: %s", exc)

    def wait_until_idle(
        self,
        *,
        timeout_sec: float = 180.0,
        min_quiet_sec: float | None = None,
        poll_sec: float = 1.0,
    ) -> tuple[bool, str]:
        """Ждёт наступления простоя станции перед установкой и рестартом службы."""
        effective_quiet = (
            self.settings.update_idle_quiet_sec if min_quiet_sec is None else max(0.0, min_quiet_sec)
        )
        idle, reason = self._safe_idle_check(min_quiet_sec=effective_quiet)
        if idle:
            return True, reason
        if timeout_sec <= 0:
            return False, reason

        deadline = time.monotonic() + timeout_sec
        step = max(0.05, poll_sec)
        while not idle:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, reason
            self._sleep_fn(min(step, remaining))
            idle, reason = self._safe_idle_check(min_quiet_sec=effective_quiet)
        return True, reason

    def _rollback(self, previous_wheel: Path | None, restart_cmd: str, error_msg: str) -> UpdateResult:
        if previous_wheel is None or not self._is_contained_wheel(previous_wheel):
            return self._fail_update(
                f"Обновление не удалось (предыдущий .whl для отката отсутствует или вне releases_dir): {error_msg}",
                clear_interrupted=True,
            )

        restarted = bool(restart_cmd.strip())
        try:
            self._installer_fn(previous_wheel)
            if restarted:
                self._restart_fn(restart_cmd)
        except Exception as rb_exc:
            return self._fail_update(
                f"{error_msg}; ошибка отката: {rb_exc}",
                clear_interrupted=True,
            )

        self._cleanup_interrupted(True, service_restarted=restarted)
        self._send_heartbeat(
            version=self.current_version,
            update_status="rolled_back",
            last_error=error_msg,
        )
        return UpdateResult(
            status="rolled_back",
            current_version=self.current_version,
            target_version=self.current_version,
            message=f"Выполнен авто-откат на {previous_wheel.name} после сбоя: {error_msg}",
            artifact_path=previous_wheel,
        )

    def _apply_verified_wheel(
        self,
        *,
        wheel_path: Path,
        target_version: str,
        channel: str,
        artifact_url: str,
        sha256: str,
        min_version: str = "",
        signature: str = "",
        previous_wheel: Path | None,
        restart_cmd: str,
        interrupted_count: int = 0,
    ) -> UpdateResult:
        """Устанавливает проверенный .whl, фиксирует состояние для /dev/tty1 и снимает блокировку по итогам."""
        prev_str = str(previous_wheel) if previous_wheel else ""
        self._write_progress(
            phase="installing",
            target_version=target_version,
            channel=channel,
            artifact_url=artifact_url,
            sha256=sha256,
            min_version=min_version,
            signature=signature,
            artifact_path=str(wheel_path),
            previous_wheel=prev_str,
            interrupted_count=interrupted_count,
        )
        self._lock_pumps_before_install()
        restarted = bool(restart_cmd.strip())
        try:
            self._installer_fn(wheel_path)
            if not self._self_test_fn():
                raise RuntimeError("smoke-тест `python -m agzs_edge --help` завершился с ошибкой")
            if restarted:
                cur_state = read_update_state(self.settings)
                self._write_progress(
                    phase="restarting",
                    target_version=target_version,
                    channel=channel,
                    artifact_url=artifact_url,
                    sha256=sha256,
                    min_version=min_version,
                    signature=signature,
                    artifact_path=str(wheel_path),
                    previous_wheel=prev_str,
                    interrupted_count=interrupted_count,
                    buttons_locked=bool(cur_state.buttons_locked) if cur_state else False,
                )
                self._restart_fn(restart_cmd)
            else:
                self._write_restart_marker()
        except Exception as exc:
            return self._rollback(previous_wheel, restart_cmd, str(exc))

        self._save_current_wheel(wheel_path)
        self._cleanup_interrupted(True, service_restarted=restarted)
        self._send_heartbeat(
            version=target_version,
            update_status="updated",
        )
        return UpdateResult(
            status="updated",
            current_version=self.current_version,
            target_version=target_version,
            message=f"Станция успешно обновлена: {self.current_version} -> {target_version}",
            artifact_path=wheel_path,
        )

    def _resume_interrupted_update(
        self,
        prev_state: UpdateProgressState,
        *,
        wait_idle_sec: float,
        min_quiet_sec: float | None,
        restart_cmd: str,
    ) -> UpdateResult | None:
        """Пытается автоматически завершить обновление, прерванное выключением питания."""
        next_interrupted = prev_state.interrupted_count + 1
        logger.warning(
            "Обнаружено прерванное обновление (%s -> %s, фаза=%s, сбоев=%d): возобновляем...",
            prev_state.current_version,
            prev_state.target_version,
            prev_state.phase,
            next_interrupted,
        )
        self._write_progress(
            phase="recovering",
            target_version=prev_state.target_version,
            channel=prev_state.channel or self.settings.update_channel,
            artifact_url=prev_state.artifact_url,
            sha256=prev_state.sha256,
            min_version=prev_state.min_version,
            signature=prev_state.signature,
            artifact_path=prev_state.artifact_path,
            previous_wheel=prev_state.previous_wheel,
            interrupted_count=next_interrupted,
        )

        raw_local_pkg = Path(prev_state.artifact_path) if prev_state.artifact_path else None
        local_pkg = raw_local_pkg if (raw_local_pkg is not None and self._is_contained_wheel(raw_local_pkg)) else None
        prev_wheel = self._read_previous_wheel(fallback_path=prev_state.previous_wheel)

        if local_pkg is not None and prev_state.sha256 and verify_sha256(local_pkg, prev_state.sha256):
            eff_channel = prev_state.channel or self.settings.update_channel
            if not self._has_valid_signature(
                version=prev_state.target_version,
                sha256=prev_state.sha256,
                min_version=prev_state.min_version or None,
                channel=eff_channel,
                artifact_url=prev_state.artifact_url,
                signature=prev_state.signature or None,
            ):
                local_pkg.unlink(missing_ok=True)
                return self._fail_update(
                    "Недействительная или отсутствует подпись релиза",
                    target_version=prev_state.target_version,
                    clear_interrupted=True,
                )

            if prev_state.target_version and not is_newer_version(
                self.current_version, prev_state.target_version
            ):
                self._save_current_wheel(local_pkg)
                self._cleanup_interrupted(True)
                self._send_heartbeat(version=self.current_version, update_status="updated")
                return UpdateResult(
                    status="updated",
                    current_version=self.current_version,
                    target_version=prev_state.target_version,
                    message=f"Возобновлено после перезагрузки: версия {self.current_version} уже активна",
                    artifact_path=local_pkg,
                )

            idle_ok, busy_reason = self.wait_until_idle(
                timeout_sec=wait_idle_sec,
                min_quiet_sec=min_quiet_sec,
            )
            if not idle_ok:
                self._cleanup_interrupted(True)
                msg = f"Возобновление обновления отложено: {busy_reason}"
                self._send_heartbeat(
                    version=self.current_version,
                    update_status="deferred_busy",
                    last_error=msg,
                )
                return UpdateResult(
                    status="deferred_busy",
                    current_version=self.current_version,
                    target_version=prev_state.target_version,
                    message=msg,
                    artifact_path=local_pkg,
                )

            return self._apply_verified_wheel(
                wheel_path=local_pkg,
                target_version=prev_state.target_version,
                channel=eff_channel,
                artifact_url=prev_state.artifact_url,
                sha256=prev_state.sha256,
                min_version=prev_state.min_version,
                signature=prev_state.signature,
                previous_wheel=prev_wheel,
                restart_cmd=restart_cmd,
                interrupted_count=next_interrupted,
            )

        if local_pkg is not None:
            local_pkg.unlink(missing_ok=True)
        return None

    def run_update(
        self,
        *,
        check_only: bool = False,
        wait_idle_sec: float = 180.0,
        min_quiet_sec: float | None = None,
        restart_cmd: str = "",
    ) -> UpdateResult:
        """Проверяет релиз на VPS и безопасно обновляет станционный узел (во время простоя, с авто-откатом)."""
        interrupted_state: UpdateProgressState | None = None
        if not check_only:
            if self.restart_marker_path is not None:
                self.restart_marker_path.unlink(missing_ok=True)
            prev_state = read_update_state(self.settings)
            if prev_state is not None and prev_state.in_progress:
                resumed = self._resume_interrupted_update(
                    prev_state,
                    wait_idle_sec=wait_idle_sec,
                    min_quiet_sec=min_quiet_sec,
                    restart_cmd=restart_cmd,
                )
                if resumed is not None:
                    return resumed
                interrupted_state = prev_state

        outbox_pending = self._safe_outbox_pending()
        has_interrupted = interrupted_state is not None
        try:
            manifest = self._manifest_fetcher(
                self.settings.vps_base_url,
                self.settings.device_token,
                station_code=self.settings.station_code,
                current_version=self.current_version,
                channel=self.settings.update_channel,
                outbox_pending=outbox_pending,
            )
        except Exception as exc:
            err = str(exc)
            if interrupted_state is not None:
                prev_wheel = self._read_previous_wheel(fallback_path=interrupted_state.previous_wheel)
                if prev_wheel is not None:
                    return self._rollback(
                        prev_wheel,
                        restart_cmd,
                        f"нет связи с VPS при возобновлении после сбоя питания: {err}",
                    )
            return self._fail_update(err, clear_interrupted=has_interrupted)

        if not manifest.published or not manifest.version.strip():
            self._cleanup_interrupted(has_interrupted)
            self._send_heartbeat(
                version=self.current_version,
                update_status="up_to_date",
            )
            return UpdateResult(
                status="up_to_date",
                current_version=self.current_version,
                target_version=self.current_version,
                message=f"Релиз для кольца {manifest.channel} ещё не опубликован, текущая версия {self.current_version}",
            )

        if not is_newer_version(self.current_version, manifest.version):
            self._cleanup_interrupted(has_interrupted)
            self._send_heartbeat(
                version=self.current_version,
                update_status="up_to_date",
            )
            return UpdateResult(
                status="up_to_date",
                current_version=self.current_version,
                target_version=manifest.version,
                message=f"Установлена актуальная версия {self.current_version} (целевая {manifest.version})",
            )

        if manifest.min_version and parse_version_tuple(self.current_version) < parse_version_tuple(
            manifest.min_version
        ):
            return self._fail_update(
                f"Требуется промежуточное обновление: текущая {self.current_version} < min_version {manifest.min_version}",
                target_version=manifest.version,
                clear_interrupted=has_interrupted,
            )

        if not self._has_valid_signature(
            version=manifest.version,
            sha256=manifest.sha256,
            min_version=manifest.min_version,
            channel=manifest.channel,
            artifact_url=manifest.artifact_url,
            signature=manifest.signature,
        ):
            return self._fail_update(
                "Недействительная или отсутствует подпись релиза",
                target_version=manifest.version,
                clear_interrupted=has_interrupted,
            )

        if check_only:
            return UpdateResult(
                status="update_available",
                current_version=self.current_version,
                target_version=manifest.version,
                message=f"Доступна новая версия {manifest.version} (канал {manifest.channel})",
            )

        if not re.fullmatch(r"[0-9A-Za-z._-]{1,64}", manifest.version) or ".." in manifest.version:
            return self._fail_update(
                f"Недопустимое имя версии артефакта: {manifest.version}",
                target_version=manifest.version,
                clear_interrupted=has_interrupted,
            )
        releases_root = self.settings.releases_dir.resolve()
        url_basename = Path(urllib.parse.urlparse(manifest.artifact_url).path).name
        wheel_pattern = (
            rf"^agzs_edge-{re.escape(manifest.version)}-"
            r"[0-9A-Za-z._-]+-[0-9A-Za-z._-]+-[0-9A-Za-z._-]+\.whl$"
        )
        wheel_filename = (
            url_basename
            if re.fullmatch(wheel_pattern, url_basename)
            else f"agzs_edge-{manifest.version}-py3-none-any.whl"
        )
        artifact_path = (releases_root / wheel_filename).resolve()
        if artifact_path.parent != releases_root:
            return self._fail_update(
                f"Недопустимый путь артефакта для версии: {manifest.version}",
                target_version=manifest.version,
                clear_interrupted=has_interrupted,
            )
        try:
            downloaded_path = self._artifact_downloader(
                manifest.artifact_url,
                artifact_path,
                device_token=self.settings.device_token,
            )
        except Exception as exc:
            return self._fail_update(
                f"Не удалось скачать артефакт {manifest.version}: {exc}",
                target_version=manifest.version,
                clear_interrupted=has_interrupted,
            )

        if not verify_sha256(downloaded_path, manifest.sha256):
            downloaded_path.unlink(missing_ok=True)
            return self._fail_update(
                f"Ошибка контрольной суммы SHA-256 для {downloaded_path.name}",
                target_version=manifest.version,
                clear_interrupted=has_interrupted,
            )

        idle_ok, busy_reason = self.wait_until_idle(
            timeout_sec=wait_idle_sec,
            min_quiet_sec=min_quiet_sec,
        )
        if not idle_ok:
            self._cleanup_interrupted(has_interrupted)
            msg = f"Обновление до {manifest.version} отложено (ждём простой станции): {busy_reason}"
            self._send_heartbeat(
                version=self.current_version,
                update_status="deferred_busy",
                last_error=msg,
            )
            return UpdateResult(
                status="deferred_busy",
                current_version=self.current_version,
                target_version=manifest.version,
                message=msg,
                artifact_path=downloaded_path,
            )

        previous_wheel = self._read_previous_wheel(
            fallback_path=interrupted_state.previous_wheel if interrupted_state else ""
        )
        interrupted_count = (interrupted_state.interrupted_count + 1) if interrupted_state else 0
        return self._apply_verified_wheel(
            wheel_path=downloaded_path,
            target_version=manifest.version,
            channel=manifest.channel,
            artifact_url=manifest.artifact_url,
            sha256=manifest.sha256,
            min_version=manifest.min_version or "",
            signature=manifest.signature or "",
            previous_wheel=previous_wheel,
            restart_cmd=restart_cmd,
            interrupted_count=interrupted_count,
        )


__all__ = [
    "CANONICAL_VERSION",
    "ED25519_PREFIX",
    "EdgeUpdater",
    "ReleaseManifest",
    "UpdateProgressState",
    "UpdateResult",
    "canonical_release_payload",
    "clear_update_state",
    "compute_sha256",
    "download_release_artifact",
    "fetch_release_manifest",
    "is_newer_version",
    "normalize_channel",
    "parse_version_tuple",
    "read_update_state",
    "report_edge_heartbeat",
    "resolve_safe_artifact_url",
    "sign_release_ed25519",
    "sign_release_manifest",
    "update_state_path",
    "verify_release_ed25519",
    "verify_release_signature",
    "verify_sha256",
    "write_update_state",
]
