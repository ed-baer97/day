"""Хеш пароля станции: pbkdf2, без открытого текста в базе."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256$120000${salt}${digest.hex()}"


_MAX_PBKDF2_ROUNDS = 1_000_000
_DUMMY_HASH = f"pbkdf2_sha256$120000${'0' * 32}${'0' * 64}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds_raw, salt, expected = encoded.split("$", 3)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    try:
        rounds = int(rounds_raw)
    except ValueError:
        return False
    if not 1 <= rounds <= _MAX_PBKDF2_ROUNDS:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), rounds)
    return hmac.compare_digest(digest.hex(), expected)


def verify_dummy_password(password: str) -> None:
    """Выполняет фиктивную проверку PBKDF2 для выравнивания времени ответа при несуществующем логине."""
    verify_password(password, _DUMMY_HASH)
