"""Зашифрованное SQLite-хранилище токенов и журнал аудита."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import sqlite3
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

from tools.token_vault import VALID_CATEGORIES
from tools.token_vault.crypto import (
    KEY_LEN,
    SCRYPT_N,
    SCRYPT_P,
    SCRYPT_R,
    VaultCryptoError,
    decrypt_bytes,
    dpapi_available,
    dpapi_protect,
    dpapi_unprotect,
    encrypt_bytes,
    generate_dek,
    generate_salt,
    unwrap_dek_with_password,
    wrap_dek_with_password,
)

_SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_SCHEMA_VERSION = "1"
MIN_MASTER_PASSWORD_LEN = 12
# Сейфы, созданные до записи kdf_* в vault_meta, оборачивали DEK этими параметрами.
_LEGACY_KDF_N = 2**15
_LEGACY_KDF_R = 8
_LEGACY_KDF_P = 1


def _require_master_password(password: str, *, label: str = "Мастер-пароль") -> None:
    if len(password) < MIN_MASTER_PASSWORD_LEN:
        raise ValueError(f"{label} должен содержать не менее {MIN_MASTER_PASSWORD_LEN} символов")


def _validated_kdf(n: int, r: int, p: int) -> tuple[int, int, int]:
    if n < 2**14 or n > 2**18 or (n & (n - 1)) != 0:
        raise VaultCryptoError("Некорректный параметр scrypt N в метаданных хранилища")
    if not 1 <= r <= 16 or not 1 <= p <= 8:
        raise VaultCryptoError("Некорректные параметры scrypt r/p в метаданных хранилища")
    return n, r, p


def kdf_params_from_meta(values: dict[str, str | None]) -> tuple[int, int, int]:
    """Возвращает параметры scrypt из метаданных либо исторические, если их ещё не записывали."""
    raw_n = values.get("kdf_n")
    raw_r = values.get("kdf_r")
    raw_p = values.get("kdf_p")
    if raw_n is None or raw_r is None or raw_p is None:
        return _LEGACY_KDF_N, _LEGACY_KDF_R, _LEGACY_KDF_P
    try:
        return _validated_kdf(int(raw_n), int(raw_r), int(raw_p))
    except ValueError as exc:
        raise VaultCryptoError("Повреждены параметры scrypt в метаданных хранилища") from exc


def default_vault_dir() -> Path:
    """Возвращает каталог локального хранилища вне git."""
    env_dir = os.environ.get("LPG_VAULT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(local_app) / "lpg-token-vault"
    return Path.home() / ".local" / "share" / "lpg-token-vault"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_secret_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or not _SECRET_NAME_RE.match(cleaned):
        raise ValueError(
            "Имя токена должно начинаться с буквы/цифры и содержать только "
            "латиницу, цифры и символы . _ : / - (до 128 символов)"
        )
    return cleaned


def normalize_category(category: str) -> str:
    cleaned = (category or "other").strip().lower()
    if cleaned not in VALID_CATEGORIES:
        raise ValueError(
            f"Неизвестная категория '{category}'. Допустимые: {', '.join(sorted(VALID_CATEGORIES))}"
        )
    return cleaned


@dataclass(frozen=True)
class SecretMeta:
    name: str
    category: str
    station: str
    description: str
    tags: tuple[str, ...]
    created_at: str
    updated_at: str
    updated_by: str

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "category": self.category,
            "station": self.station,
            "description": self.description,
            "tags": list(self.tags),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
        }


@dataclass(frozen=True)
class SecretRecord:
    meta: SecretMeta
    value: str


@dataclass(frozen=True)
class AuditEntry:
    id: int
    ts: str
    actor: str
    action: str
    secret_name: str
    reason: str
    decision: str
    details: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "ts": self.ts,
            "actor": self.actor,
            "action": self.action,
            "secret_name": self.secret_name,
            "reason": self.reason,
            "decision": self.decision,
            "details": self.details,
        }


class VaultLockedError(RuntimeError):
    """Хранилище заблокировано — требуется разблокировка."""


class VaultNotFoundError(KeyError):
    """Запрошенный токен не найден."""


class VaultStore:
    """Потокобезопасное локальное хранилище токенов в SQLite (AES-256-GCM)."""

    def __init__(self, vault_dir: Path | None = None) -> None:
        self.vault_dir = Path(vault_dir) if vault_dir is not None else default_vault_dir()
        self.db_path = self.vault_dir / "vault.db"
        self._lock = threading.RLock()
        self._dek: bytes | None = None

    def _connect(self) -> sqlite3.Connection:
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextlib.contextmanager
    def _db_session(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS vault_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS secrets (
                name TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                station TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                updated_by TEXT NOT NULL DEFAULT 'gui'
            );
            CREATE INDEX IF NOT EXISTS idx_secrets_category ON secrets(category);
            CREATE INDEX IF NOT EXISTS idx_secrets_station ON secrets(station);
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                secret_name TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                decision TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);
            """
        )

    def _get_meta(self, conn: sqlite3.Connection, key: str) -> str | None:
        row = conn.execute("SELECT value FROM vault_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO vault_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _del_meta(self, conn: sqlite3.Connection, key: str) -> None:
        conn.execute("DELETE FROM vault_meta WHERE key = ?", (key,))

    def exists(self) -> bool:
        with self._lock:
            if not self.db_path.is_file():
                return False
            with self._db_session() as conn:
                self._ensure_schema(conn)
                return self._get_meta(conn, "wrapped_dek_password") is not None

    def is_unlocked(self) -> bool:
        with self._lock:
            return self._dek is not None

    def has_dpapi(self) -> bool:
        with self._lock:
            if not self.exists():
                return False
            with self._db_session() as conn:
                return self._get_meta(conn, "wrapped_dek_dpapi") is not None

    def _kdf_params(self, conn: sqlite3.Connection) -> tuple[int, int, int]:
        return kdf_params_from_meta(
            {
                "kdf_n": self._get_meta(conn, "kdf_n"),
                "kdf_r": self._get_meta(conn, "kdf_r"),
                "kdf_p": self._get_meta(conn, "kdf_p"),
            }
        )

    def _write_kdf_params(self, conn: sqlite3.Connection, n: int, r: int, p: int) -> None:
        self._set_meta(conn, "kdf_n", str(n))
        self._set_meta(conn, "kdf_r", str(r))
        self._set_meta(conn, "kdf_p", str(p))

    def initialize(self, master_password: str, *, enable_dpapi: bool = False) -> None:
        """Создаёт новое хранилище с мастер-паролем и опциональной обёрткой DPAPI."""
        _require_master_password(master_password)
        with self._lock:
            if self.exists():
                raise RuntimeError("Хранилище уже инициализировано")
            dek = generate_dek()
            salt = generate_salt()
            wrapped_pw = wrap_dek_with_password(
                dek, master_password, salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P
            )
            wrapped_dpapi: str | None = None
            if enable_dpapi and dpapi_available():
                wrapped_dpapi = dpapi_protect(dek)

            with self._db_session() as conn:
                self._ensure_schema(conn)
                self._set_meta(conn, "schema_version", _SCHEMA_VERSION)
                self._set_meta(conn, "created_at", _utc_now())
                self._set_meta(conn, "kdf_salt", base64.b64encode(salt).decode("ascii"))
                self._write_kdf_params(conn, SCRYPT_N, SCRYPT_R, SCRYPT_P)
                self._set_meta(conn, "wrapped_dek_password", wrapped_pw)
                if wrapped_dpapi is not None:
                    self._set_meta(conn, "wrapped_dek_dpapi", wrapped_dpapi)
                self._insert_audit(
                    conn,
                    actor="gui",
                    action="init",
                    secret_name="",
                    reason="Инициализация хранилища",
                    decision="ok",
                    details=f"dpapi={wrapped_dpapi is not None}",
                )
            self._dek = dek

    def unlock_with_password(self, master_password: str, *, actor: str = "gui") -> bool:
        """Разблокирует хранилище мастер-паролем."""
        with self._lock:
            if not self.exists():
                raise RuntimeError("Хранилище ещё не создано")
            with self._db_session() as conn:
                salt_b64 = self._get_meta(conn, "kdf_salt")
                wrapped_pw = self._get_meta(conn, "wrapped_dek_password")
                if not salt_b64 or not wrapped_pw:
                    raise RuntimeError("Метаданные хранилища повреждены")
                try:
                    salt = base64.b64decode(salt_b64.encode("ascii"), validate=True)
                    kdf_n, kdf_r, kdf_p = self._kdf_params(conn)
                    dek = unwrap_dek_with_password(
                        wrapped_pw, master_password, salt, n=kdf_n, r=kdf_r, p=kdf_p
                    )
                except (VaultCryptoError, ValueError, TypeError):
                    self._insert_audit(conn, actor, "unlock", "", "Вход по паролю", "denied", "")
                    return False
                self._dek = dek
                self._insert_audit(conn, actor, "unlock", "", "Вход по паролю", "ok", "")
                return True

    def unlock_with_dpapi(self, *, actor: str = "gui") -> bool:
        """Разблокирует хранилище через Windows DPAPI текущей учётной записи."""
        with self._lock:
            if not dpapi_available() or not self.exists():
                return False
            with self._db_session() as conn:
                wrapped_dpapi = self._get_meta(conn, "wrapped_dek_dpapi")
                if not wrapped_dpapi:
                    return False
                try:
                    dek = dpapi_unprotect(wrapped_dpapi)
                except VaultCryptoError:
                    self._insert_audit(conn, actor, "unlock", "", "Вход через DPAPI", "denied", "")
                    return False
                if len(dek) != KEY_LEN:
                    self._insert_audit(conn, actor, "unlock", "", "Вход через DPAPI", "denied", "")
                    return False
                self._dek = dek
                self._insert_audit(conn, actor, "unlock", "", "Вход через DPAPI", "ok", "")
                return True

    def enable_dpapi(self) -> None:
        """Сохраняет копию DEK, защищённую Windows DPAPI."""
        with self._lock:
            dek = self._require_dek()
            if not dpapi_available():
                raise VaultCryptoError("Windows DPAPI недоступен на этой платформе")
            wrapped = dpapi_protect(dek)
            with self._db_session() as conn:
                self._set_meta(conn, "wrapped_dek_dpapi", wrapped)
                self._insert_audit(conn, "gui", "dpapi_enable", "", "", "ok", "")

    def disable_dpapi(self) -> None:
        """Удаляет Windows DPAPI обёртку ключа."""
        with self._lock:
            self._require_dek()
            with self._db_session() as conn:
                self._del_meta(conn, "wrapped_dek_dpapi")
                self._insert_audit(conn, "gui", "dpapi_disable", "", "", "ok", "")

    def change_password(self, old_password: str, new_password: str) -> None:
        """Меняет мастер-пароль (переоборачивает DEK без перешифровки записей)."""
        _require_master_password(new_password, label="Новый мастер-пароль")
        with self._lock:
            if not self.exists():
                raise RuntimeError("Хранилище ещё не создано")
            try:
                with self._db_session() as conn:
                    salt_b64 = self._get_meta(conn, "kdf_salt")
                    wrapped_pw = self._get_meta(conn, "wrapped_dek_password")
                    if not salt_b64 or not wrapped_pw:
                        raise RuntimeError("Метаданные хранилища повреждены")
                    try:
                        salt = base64.b64decode(salt_b64.encode("ascii"), validate=True)
                        kdf_n, kdf_r, kdf_p = self._kdf_params(conn)
                        dek = unwrap_dek_with_password(
                            wrapped_pw, old_password, salt, n=kdf_n, r=kdf_r, p=kdf_p
                        )
                    except (VaultCryptoError, ValueError, TypeError) as exc:
                        raise VaultCryptoError("Неверный текущий мастер-пароль") from exc

                    new_salt = generate_salt()
                    new_wrapped = wrap_dek_with_password(
                        dek, new_password, new_salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P
                    )
                    self._set_meta(conn, "kdf_salt", base64.b64encode(new_salt).decode("ascii"))
                    self._write_kdf_params(conn, SCRYPT_N, SCRYPT_R, SCRYPT_P)
                    self._set_meta(conn, "wrapped_dek_password", new_wrapped)
                    self._insert_audit(conn, "gui", "change_password", "", "", "ok", "")
            except VaultCryptoError:
                self.log_audit(actor="gui", action="change_password", decision="denied")
                raise

    def lock(self, *, actor: str = "gui") -> None:
        """Блокирует хранилище, удаляя DEK из памяти."""
        with self._lock:
            was_unlocked = self._dek is not None
            self._dek = None
            if was_unlocked and self.db_path.is_file():
                with self._db_session() as conn:
                    self._insert_audit(conn, actor, "lock", "", "", "ok", "")

    def _require_dek(self) -> bytes:
        if self._dek is None:
            raise VaultLockedError("Хранилище заблокировано")
        return self._dek

    def list_secrets(
        self,
        *,
        category: str | None = None,
        station: str | None = None,
        query: str | None = None,
    ) -> list[SecretMeta]:
        """Возвращает метаданные токенов без расшифровки значений."""
        with self._lock:
            self._require_dek()
            clauses: list[str] = []
            params: list[object] = []
            if category and category != "all":
                clauses.append("category = ?")
                params.append(normalize_category(category))
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            sql = (
                "SELECT name, category, station, description, tags_json, "
                "created_at, updated_at, updated_by "
                f"FROM secrets {where_sql} ORDER BY category, station, name"
            )
            with self._db_session() as conn:
                rows = conn.execute(sql, params).fetchall()
            items = [self._row_to_meta(row) for row in rows]
            if station:
                st_q = station.strip().casefold()
                items = [m for m in items if st_q in m.station.casefold()]
            if query:
                q = query.strip().casefold()
                items = [
                    m
                    for m in items
                    if (
                        q in m.name.casefold()
                        or q in m.description.casefold()
                        or q in m.station.casefold()
                        or any(q in t.casefold() for t in m.tags)
                    )
                ]
            return items

    def get_secret_meta(self, name: str) -> SecretMeta:
        """Возвращает метаданные секрета по имени без расшифровки значения."""
        cleaned = validate_secret_name(name)
        with self._lock:
            self._require_dek()
            with self._db_session() as conn:
                row = conn.execute(
                    "SELECT name, category, station, description, tags_json, "
                    "created_at, updated_at, updated_by "
                    "FROM secrets WHERE name = ?",
                    (cleaned,),
                ).fetchone()
            if row is None:
                raise VaultNotFoundError(f"Токен '{cleaned}' не найден")
            return self._row_to_meta(row)

    def get_secret(self, name: str) -> SecretRecord:
        """Возвращает расшифрованный секрет по имени."""
        cleaned = validate_secret_name(name)
        with self._lock:
            dek = self._require_dek()
            with self._db_session() as conn:
                row = conn.execute(
                    "SELECT name, category, station, description, tags_json, "
                    "nonce, ciphertext, created_at, updated_at, updated_by "
                    "FROM secrets WHERE name = ?",
                    (cleaned,),
                ).fetchone()
            if row is None:
                raise VaultNotFoundError(f"Токен '{cleaned}' не найден")
            plaintext = decrypt_bytes(
                dek,
                bytes(row["nonce"]),
                bytes(row["ciphertext"]),
                aad=cleaned.encode("utf-8"),
            )
            return SecretRecord(meta=self._row_to_meta(row), value=plaintext.decode("utf-8"))

    def set_secret(
        self,
        *,
        name: str,
        value: str,
        category: str = "other",
        station: str = "",
        description: str = "",
        tags: Iterable[str] = (),
        updated_by: str = "gui",
    ) -> SecretMeta:
        """Создаёт или обновляет зашифрованный секрет."""
        cleaned = validate_secret_name(name)
        cat = normalize_category(category)
        clean_tags = tuple(dict.fromkeys(t.strip() for t in tags if t and t.strip()))
        now = _utc_now()
        with self._lock:
            dek = self._require_dek()
            nonce, ct = encrypt_bytes(dek, value.encode("utf-8"), aad=cleaned.encode("utf-8"))
            with self._db_session() as conn:
                existing = conn.execute(
                    "SELECT created_at FROM secrets WHERE name = ?", (cleaned,)
                ).fetchone()
                created_at = str(existing["created_at"]) if existing is not None else now
                conn.execute(
                    """
                    INSERT INTO secrets(
                        name, category, station, description, tags_json,
                        nonce, ciphertext, created_at, updated_at, updated_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        category = excluded.category,
                        station = excluded.station,
                        description = excluded.description,
                        tags_json = excluded.tags_json,
                        nonce = excluded.nonce,
                        ciphertext = excluded.ciphertext,
                        updated_at = excluded.updated_at,
                        updated_by = excluded.updated_by
                    """,
                    (
                        cleaned,
                        cat,
                        station.strip(),
                        description.strip(),
                        json.dumps(list(clean_tags), ensure_ascii=False),
                        nonce,
                        ct,
                        created_at,
                        now,
                        updated_by,
                    ),
                )
            return SecretMeta(
                name=cleaned,
                category=cat,
                station=station.strip(),
                description=description.strip(),
                tags=clean_tags,
                created_at=created_at,
                updated_at=now,
                updated_by=updated_by,
            )

    def delete_secret(self, name: str) -> bool:
        """Удаляет секрет по имени. Возвращает True, если запись существовала."""
        cleaned = validate_secret_name(name)
        with self._lock:
            self._require_dek()
            with self._db_session() as conn:
                cur = conn.execute("DELETE FROM secrets WHERE name = ?", (cleaned,))
                return cur.rowcount > 0

    def import_dotenv(
        self,
        dotenv_path: Path,
        *,
        prefix: str = "server/",
        category: str = "central_server",
        station: str = "",
        updated_by: str = "gui",
    ) -> list[str]:
        """Импортирует пары KEY=VALUE из .env файла в хранилище."""
        imported: list[str] = []
        text = dotenv_path.read_text(encoding="utf-8")
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[7:].strip()
            raw_val = val.strip()
            if raw_val.startswith(('"', "'")):
                quote = raw_val[0]
                chars: list[str] = []
                idx = 1
                while idx < len(raw_val):
                    ch = raw_val[idx]
                    if quote == '"' and ch == "\\" and idx + 1 < len(raw_val) and raw_val[idx + 1] in ('"', "\\"):
                        chars.append(raw_val[idx + 1])
                        idx += 2
                        continue
                    if ch == quote:
                        break
                    chars.append(ch)
                    idx += 1
                parsed_val = "".join(chars)
            else:
                parsed_val = raw_val.split(" #", 1)[0].split("\t#", 1)[0].strip()
            if not key or not parsed_val or parsed_val == "change-me":
                continue
            secret_name = f"{prefix}{key.lower()}"
            try:
                validate_secret_name(secret_name)
            except ValueError:
                continue
            self.set_secret(
                name=secret_name,
                value=parsed_val,
                category=category,
                station=station,
                description=f"Импорт из {dotenv_path.name} ({key})",
                tags=("env-import",),
                updated_by=updated_by,
            )
            imported.append(secret_name)
        return imported

    def log_audit(
        self,
        *,
        actor: str,
        action: str,
        secret_name: str = "",
        reason: str = "",
        decision: str = "ok",
        details: str = "",
    ) -> None:
        with self._lock:
            if not self.db_path.is_file():
                return
            with self._db_session() as conn:
                self._ensure_schema(conn)
                self._insert_audit(conn, actor, action, secret_name, reason, decision, details)

    def list_audit(self, *, limit: int = 200) -> list[AuditEntry]:
        with self._lock:
            if not self.db_path.is_file():
                return []
            with self._db_session() as conn:
                self._ensure_schema(conn)
                rows = conn.execute(
                    "SELECT id, ts, actor, action, secret_name, reason, decision, details "
                    "FROM audit_log ORDER BY id DESC LIMIT ?",
                    (max(1, min(limit, 1000)),),
                ).fetchall()
            return [
                AuditEntry(
                    id=int(r["id"]),
                    ts=str(r["ts"]),
                    actor=str(r["actor"]),
                    action=str(r["action"]),
                    secret_name=str(r["secret_name"]),
                    reason=str(r["reason"]),
                    decision=str(r["decision"]),
                    details=str(r["details"]),
                )
                for r in rows
            ]

    def clear_audit(self) -> None:
        with self._lock:
            if not self.db_path.is_file():
                return
            with self._db_session() as conn:
                conn.execute("DELETE FROM audit_log")

    def _insert_audit(
        self,
        conn: sqlite3.Connection,
        actor: str,
        action: str,
        secret_name: str,
        reason: str,
        decision: str,
        details: str,
    ) -> None:
        conn.execute(
            "INSERT INTO audit_log(ts, actor, action, secret_name, reason, decision, details) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_utc_now(), actor, action, secret_name, reason, decision, details),
        )

    @staticmethod
    def _row_to_meta(row: sqlite3.Row) -> SecretMeta:
        try:
            tags_raw = json.loads(str(row["tags_json"]))
            tags = tuple(str(t) for t in tags_raw) if isinstance(tags_raw, list) else ()
        except json.JSONDecodeError:
            tags = ()
        return SecretMeta(
            name=str(row["name"]),
            category=str(row["category"]),
            station=str(row["station"]),
            description=str(row["description"]),
            tags=tags,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            updated_by=str(row["updated_by"]),
        )
