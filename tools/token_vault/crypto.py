"""Криптографический слой хранилища: AES-256-GCM, scrypt KDF и Windows DPAPI."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import os
import secrets
import sys
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_LEN = 32
NONCE_LEN = 12
SALT_LEN = 16
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1

_DEK_AAD = b"lpg-token-vault:dek:v1"
_DPAPI_ENTROPY = b"lpg-token-vault:dpapi:v1"


class VaultCryptoError(Exception):
    """Ошибка расшифровки или проверки целостности данных хранилища."""


def generate_dek() -> bytes:
    """Генерирует случайный 256-битный ключ шифрования данных (DEK)."""
    return secrets.token_bytes(KEY_LEN)


def generate_salt() -> bytes:
    """Генерирует случайную 128-битную соль для KDF."""
    return secrets.token_bytes(SALT_LEN)


def derive_kek(
    password: str,
    salt: bytes,
    *,
    n: int = SCRYPT_N,
    r: int = SCRYPT_R,
    p: int = SCRYPT_P,
) -> bytes:
    """Выводит 256-битный ключ обёртки (KEK) из мастер-пароля через scrypt."""
    if not password:
        raise ValueError("Мастер-пароль не может быть пустым")
    # scrypt занимает около 128 * N * r байт. Запас нужен, если в метаданных параметры выше текущих.
    needed = 128 * n * r
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=max(64 * 1024 * 1024, needed + 8 * 1024 * 1024),
        dklen=KEY_LEN,
    )


def encrypt_bytes(key: bytes, plaintext: bytes, aad: bytes = b"") -> tuple[bytes, bytes]:
    """Шифрует данные алгоритмом AES-256-GCM. Возвращает (nonce, ciphertext_with_tag)."""
    nonce = os.urandom(NONCE_LEN)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    return nonce, ciphertext


def decrypt_bytes(key: bytes, nonce: bytes, ciphertext: bytes, aad: bytes = b"") -> bytes:
    """Расшифровывает данные AES-256-GCM и проверяет тег аутентификации."""
    if len(nonce) != NONCE_LEN:
        raise VaultCryptoError("Некорректный размер nonce")
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise VaultCryptoError("Неверный ключ или повреждённые данные") from exc


def wrap_dek_with_password(
    dek: bytes,
    password: str,
    salt: bytes,
    *,
    n: int = SCRYPT_N,
    r: int = SCRYPT_R,
    p: int = SCRYPT_P,
) -> str:
    """Оборачивает DEK ключом, полученным из мастер-пароля. Возвращает base64-строку."""
    kek = derive_kek(password, salt, n=n, r=r, p=p)
    nonce, ct = encrypt_bytes(kek, dek, aad=_DEK_AAD)
    return base64.b64encode(nonce + ct).decode("ascii")


def unwrap_dek_with_password(
    wrapped_b64: str,
    password: str,
    salt: bytes,
    *,
    n: int = SCRYPT_N,
    r: int = SCRYPT_R,
    p: int = SCRYPT_P,
) -> bytes:
    """Извлекает DEK с помощью мастер-пароля."""
    try:
        raw = base64.b64decode(wrapped_b64.encode("ascii"), validate=True)
    except (ValueError, TypeError) as exc:
        raise VaultCryptoError("Повреждённые base64-данные ключа") from exc
    if len(raw) <= NONCE_LEN:
        raise VaultCryptoError("Повреждённый контейнер ключа")
    nonce, ct = raw[:NONCE_LEN], raw[NONCE_LEN:]
    kek = derive_kek(password, salt, n=n, r=r, p=p)
    dek = decrypt_bytes(kek, nonce, ct, aad=_DEK_AAD)
    if len(dek) != KEY_LEN:
        raise VaultCryptoError("Некорректная длина ключа DEK")
    return dek


# --- Windows DPAPI (CryptProtectData / CryptUnprotectData) ---


if sys.platform == "win32":
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    def _make_blob(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array[ctypes.c_char]]:
        buf = ctypes.create_string_buffer(data, len(data))
        blob = _DATA_BLOB(len(data), buf)
        return blob, buf

    _DPAPI_DLLS: tuple[Any, Any] | None = None

    def _setup_dpapi() -> tuple[Any, Any]:
        """Настраивает строгие ctypes-сигнатуры Win32 DPAPI один раз и кэширует WinDLL."""
        nonlocal_cache = globals().get("_DPAPI_DLLS")
        if nonlocal_cache is not None:
            return nonlocal_cache
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        kernel32.LocalFree.restype = wintypes.HLOCAL
        pair = (crypt32, kernel32)
        globals()["_DPAPI_DLLS"] = pair
        return pair


def dpapi_available() -> bool:
    """Возвращает True на Windows, где доступен crypt32.CryptProtectData."""
    return sys.platform == "win32"


def dpapi_protect(data: bytes) -> str:
    """Шифрует байты с привязкой к текущей учётной записи Windows (DPAPI)."""
    if not dpapi_available():
        raise VaultCryptoError("Windows DPAPI недоступен на этой платформе")

    crypt32, kernel32 = _setup_dpapi()

    in_blob, _in_buf = _make_blob(data)
    entropy_blob, _ent_buf = _make_blob(_DPAPI_ENTROPY)
    out_blob = _DATA_BLOB()

    # CRYPTPROTECT_UI_FORBIDDEN = 0x01
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "LPG Token Vault",
        ctypes.byref(entropy_blob),
        None,
        None,
        0x01,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise VaultCryptoError(f"Ошибка Windows DPAPI CryptProtectData: {ctypes.get_last_error()}")
    try:
        protected = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)
    return base64.b64encode(protected).decode("ascii")


def dpapi_unprotect(protected_b64: str) -> bytes:
    """Расшифровывает байты, защищённые Windows DPAPI текущей учётной записи."""
    if not dpapi_available():
        raise VaultCryptoError("Windows DPAPI недоступен на этой платформе")

    try:
        raw = base64.b64decode(protected_b64.encode("ascii"), validate=True)
    except (ValueError, TypeError) as exc:
        raise VaultCryptoError("Повреждённые base64-данные DPAPI") from exc
    crypt32, kernel32 = _setup_dpapi()

    in_blob, _in_buf = _make_blob(raw)
    entropy_blob, _ent_buf = _make_blob(_DPAPI_ENTROPY)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        0x01,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise VaultCryptoError(f"Ошибка Windows DPAPI CryptUnprotectData: {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def generate_token(length: int = 32) -> str:
    """Генерирует криптостойкий URL-безопасный токен."""
    return secrets.token_urlsafe(length)
