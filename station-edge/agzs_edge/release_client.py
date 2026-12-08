"""Сетевой клиент OTA-манифестов, heartbeat и безопасной загрузки .whl с центрального VPS."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from agzs_edge.config import MAX_PUMP_ADDRESS, validate_vps_url
from agzs_edge.release_signing import parse_version_tuple
from agzs_edge.sync import send_vps_request

logger = logging.getLogger(__name__)

_MAX_ARTIFACT_BYTES = 50 * 1024 * 1024


@dataclass(frozen=True)
class ReleaseManifest:
    """Манифест целевого релиза station-edge, полученный с центрального VPS."""

    version: str
    artifact_url: str = ""
    sha256: str = ""
    channel: str = "stable"
    min_version: str | None = None
    notes: str = ""
    signature: str | None = None
    update_required: bool = False
    published: bool = True


def is_newer_version(current: str, candidate: str) -> bool:
    """Возвращает True, если версия candidate новее current."""
    if not candidate.strip():
        return False
    return parse_version_tuple(candidate) > parse_version_tuple(current)


def compute_sha256(file_path: Path) -> str:
    """Вычисляет SHA-256 хэш файла в hex (нижний регистр)."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(65_536):
            digest.update(chunk)
    return digest.hexdigest().lower()


def verify_sha256(file_path: Path, expected_sha256: str) -> bool:
    """Проверяет соответствие SHA-256 файла ожидаемому хэшу."""
    expected = expected_sha256.strip().lower()
    if not expected or expected == "0" * 64 or not file_path.is_file():
        return False
    return compute_sha256(file_path) == expected


def _url_origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, host, port


def resolve_safe_artifact_url(
    vps_base_url: str,
    artifact_url: str,
    *,
    allow_insecure_http: bool = False,
) -> str:
    """Разрешает только относительный путь (/releases/...) или тот же origin, что и VPS."""
    safe_base = validate_vps_url(vps_base_url, allow_insecure_http=allow_insecure_http)
    raw = (artifact_url or "").strip()
    if not raw:
        raise ValueError("пустой URL артефакта релиза")
    if raw.startswith("//"):
        raise ValueError(f"небезопасный protocol-relative URL артефакта: {artifact_url}")
    if raw.startswith("/"):
        return f"{safe_base}{raw}"
    validate_vps_url(raw, allow_insecure_http=allow_insecure_http)
    if _url_origin(raw) != _url_origin(safe_base):
        raise ValueError(
            f"URL артефакта указывает на чужой хост ({_url_origin(raw)[1]} != {_url_origin(safe_base)[1]})"
        )
    return raw


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, expected_origin: tuple[str, str, int]) -> None:
        super().__init__()
        self._expected_origin = expected_origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        target = urllib.parse.urljoin(req.full_url, newurl)
        if _url_origin(target) != self._expected_origin:
            raise ValueError(f"Перенаправление скачивания артефакта на чужой адрес запрещено: {target}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_release_manifest(
    vps_base_url: str,
    device_token: str,
    *,
    station_code: str,
    current_version: str,
    channel: str = "stable",
    outbox_pending: int = 0,
    allow_insecure_http: bool = False,
    timeout_sec: float = 10.0,
) -> ReleaseManifest:
    """Запрашивает манифест целевого релиза с центрального сервера."""
    query = urllib.parse.urlencode(
        {
            "channel": channel,
            "station_code": station_code,
            "current_version": current_version,
            "outbox_pending": str(max(0, outbox_pending)),
        }
    )
    res = send_vps_request(
        vps_base_url,
        f"/api/v1/ingest/edge/release?{query}",
        device_token,
        method="GET",
        allow_insecure_http=allow_insecure_http,
        timeout_sec=timeout_sec,
    )
    if not res.ok:
        raise RuntimeError(res.error_text or "Ошибка связи с VPS при проверке релиза")

    data = json.loads(res.response_text)
    if not isinstance(data, dict):
        raise ValueError("Некорректный JSON-манифест релиза от VPS")

    published = bool(data.get("published", True))
    if not published or not str(data.get("version") or "").strip():
        return ReleaseManifest(
            version="",
            artifact_url="",
            sha256="",
            channel=str(data.get("channel") or channel),
            min_version=None,
            notes=str(data.get("notes") or ""),
            signature=None,
            update_required=False,
            published=False,
        )

    artifact_url = resolve_safe_artifact_url(
        vps_base_url,
        str(data.get("artifact_url") or ""),
        allow_insecure_http=allow_insecure_http,
    )
    raw_sig = data.get("signature")
    return ReleaseManifest(
        version=str(data["version"]),
        artifact_url=artifact_url,
        sha256=str(data["sha256"]),
        channel=str(data.get("channel") or channel),
        min_version=data.get("min_version"),
        notes=str(data.get("notes") or ""),
        signature=str(raw_sig) if raw_sig is not None else None,
        update_required=bool(data.get("update_required", False)),
        published=True,
    )


def report_edge_heartbeat(
    vps_base_url: str,
    device_token: str,
    *,
    station_code: str,
    station_id: str,
    current_version: str,
    channel: str,
    outbox_pending: int,
    active_pumps: int,
    update_status: str,
    last_error: str | None = None,
    allow_insecure_http: bool = False,
    timeout_sec: float = 10.0,
) -> bool:
    """Отправляет на центральный VPS версию узла, очередь outbox и статус обновления."""
    payload = {
        "station_code": station_code,
        "station_id": station_id or None,
        "current_version": current_version,
        "channel": channel,
        "outbox_pending": max(0, int(outbox_pending)),
        "active_pumps": max(0, min(MAX_PUMP_ADDRESS, int(active_pumps))),
        "update_status": update_status,
        "last_error": last_error[:1024] if last_error else None,
    }
    res = send_vps_request(
        vps_base_url,
        "/api/v1/ingest/edge/heartbeat",
        device_token,
        method="POST",
        body_text=json.dumps(payload, ensure_ascii=False),
        allow_insecure_http=allow_insecure_http,
        timeout_sec=timeout_sec,
    )
    if not res.ok:
        logger.debug("Не удалось отправить heartbeat на VPS: %s", res.error_text)
    return res.ok


def download_release_artifact(
    artifact_url: str,
    dest_path: Path,
    *,
    device_token: str = "",
    vps_base_url: str = "",
    allow_insecure_http: bool = False,
    timeout_sec: float = 60.0,
) -> Path:
    """Атомарно скачивает артефакт (.whl) только с origin центрального VPS и без cross-origin редиректов."""
    if vps_base_url.strip():
        safe_url = resolve_safe_artifact_url(
            vps_base_url, artifact_url, allow_insecure_http=allow_insecure_http
        )
    else:
        safe_url = validate_vps_url(artifact_url, allow_insecure_http=allow_insecure_http)

    origin = _url_origin(safe_url)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.is_symlink():
        raise ValueError(f"Целевой путь артефакта не может быть симлинком: {dest_path}")
    headers: dict[str, str] = {}
    if device_token:
        headers["X-Device-Token"] = device_token
    req = urllib.request.Request(url=safe_url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_SameOriginRedirectHandler(origin))
    total_written = 0
    tmp_path: Path | None = None
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            fd, tmp_name = tempfile.mkstemp(prefix=".dl_", suffix=".part", dir=str(dest_path.parent))
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "wb") as fh:
                while chunk := resp.read(65_536):
                    total_written += len(chunk)
                    if total_written > _MAX_ARTIFACT_BYTES:
                        raise ValueError(
                            f"Размер артефакта превысил допустимый лимит ({_MAX_ARTIFACT_BYTES} байт)"
                        )
                    fh.write(chunk)
        tmp_path.replace(dest_path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return dest_path
