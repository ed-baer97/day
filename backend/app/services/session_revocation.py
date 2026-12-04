"""In-memory revocation timestamps for user sessions (stdlib-only, safe for services)."""

from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_user_invalidated_at: dict[str, float] = {}
_DEFAULT_TTL_SECONDS = 12 * 3600


def invalidate_user_sessions(username: str) -> None:
    cleaned = username.strip().lower()
    if not cleaned:
        return
    with _lock:
        _user_invalidated_at[cleaned] = time.time()


def is_user_token_invalidated(username: str, expires: int, *, ttl_seconds: int = _DEFAULT_TTL_SECONDS) -> bool:
    cleaned = username.strip().lower()
    if not cleaned:
        return False
    with _lock:
        invalidated_at = _user_invalidated_at.get(cleaned)
    if invalidated_at is None:
        return False
    return expires <= invalidated_at + ttl_seconds


def reset_session_revocations() -> None:
    with _lock:
        _user_invalidated_at.clear()
