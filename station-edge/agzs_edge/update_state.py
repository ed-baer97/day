"""Атомарное файловое состояние процесса автообновления station-edge (для /dev/tty1 и serve)."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from agzs_edge.config import EdgeSettings

_UPDATE_STATE_FILENAME = "station_edge_update_state.json"


@dataclass(frozen=True)
class UpdateProgressState:
    """Персистентное состояние процесса обновления (для /dev/tty1 и возобновления после сбоя питания)."""

    in_progress: bool
    phase: str  # downloading | waiting_idle | installing | restarting | recovering | completed | failed
    current_version: str
    target_version: str
    channel: str
    message: str
    artifact_url: str = ""
    sha256: str = ""
    min_version: str = ""
    signature: str = ""
    artifact_path: str = ""
    previous_wheel: str = ""
    interrupted_count: int = 0
    updated_at: str = ""
    buttons_locked: bool = False


def update_state_path(settings: EdgeSettings) -> Path:
    """Возвращает путь к файлу состояния обновления рядом с локальной БД."""
    return settings.db_path.parent / _UPDATE_STATE_FILENAME


def read_update_state(settings: EdgeSettings) -> UpdateProgressState | None:
    """Безопасно читает состояние обновления (в режиме только чтения без прав администратора)."""
    path = update_state_path(settings)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return UpdateProgressState(
            in_progress=bool(raw.get("in_progress", False)),
            phase=str(raw.get("phase") or ""),
            current_version=str(raw.get("current_version") or ""),
            target_version=str(raw.get("target_version") or ""),
            channel=str(raw.get("channel") or "stable"),
            message=str(raw.get("message") or ""),
            artifact_url=str(raw.get("artifact_url") or ""),
            sha256=str(raw.get("sha256") or ""),
            min_version=str(raw.get("min_version") or ""),
            signature=str(raw.get("signature") or ""),
            artifact_path=str(raw.get("artifact_path") or ""),
            previous_wheel=str(raw.get("previous_wheel") or ""),
            interrupted_count=int(raw.get("interrupted_count", 0) or 0),
            updated_at=str(raw.get("updated_at") or ""),
            buttons_locked=bool(raw.get("buttons_locked", False)),
        )
    except Exception:
        return None


def write_update_state(settings: EdgeSettings, state: UpdateProgressState) -> None:
    """Атомарно записывает состояние обновления на диск (переживает отключение питания)."""
    path = update_state_path(settings)
    if path.is_symlink():
        raise ValueError(f"Недопустимый симлинк состояния обновления: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    stamped = UpdateProgressState(
        in_progress=state.in_progress,
        phase=state.phase,
        current_version=state.current_version,
        target_version=state.target_version,
        channel=state.channel,
        message=state.message,
        artifact_url=state.artifact_url,
        sha256=state.sha256,
        min_version=state.min_version,
        signature=state.signature,
        artifact_path=state.artifact_path,
        previous_wheel=state.previous_wheel,
        interrupted_count=state.interrupted_count,
        updated_at=datetime.now(timezone.utc).isoformat(),
        buttons_locked=state.buttons_locked,
    )
    tmp_fd, tmp_raw = tempfile.mkstemp(prefix=".update_state_", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_raw)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(stamped), ensure_ascii=False, indent=2))
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o644)
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def clear_update_state(settings: EdgeSettings) -> None:
    """Снимает флаг активного обновления (возвращает монитор tty1 к обычному табло)."""
    with contextlib.suppress(OSError):
        update_state_path(settings).unlink(missing_ok=True)
