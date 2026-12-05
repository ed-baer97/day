"""In-memory revocation timestamps for user sessions (stdlib-only, safe for services)."""

from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_user_invalidated_at: dict[str, float] = {}
_DEFAULT_TTL_SECONDS = 12 * 3600


def _prune_expired_locked(now: float, ttl_seconds: int = _DEFAULT_TTL_SECONDS) -> None:
    cutoff = now - (ttl_seconds + 3600)
    stale = [user for user, ts in _user_invalidated_at.items() if ts < cutoff]
    for user in stale:
        _user_invalidated_at.pop(user, None)


def invalidate_user_sessions(username: str) -> None:
    cleaned = username.strip().lower()
    if not cleaned:
        return
    now = time.time()
    with _lock:
        _prune_expired_locked(now)
        _user_invalidated_at[cleaned] = now


def min_valid_expires_for(username: str, ttl_seconds: int = _DEFAULT_TTL_SECONDS) -> int | None:
    cleaned = username.strip().lower()
    if not cleaned:
        return None
    with _lock:
        invalidated_at = _user_invalidated_at.get(cleaned)
    if invalidated_at is None:
        return None
    return int(invalidated_at) + ttl_seconds + 1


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
