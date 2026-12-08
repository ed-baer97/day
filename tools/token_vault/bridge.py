"""Локальный HTTP-мост (127.0.0.1) между MCP-сервером ИИ и GUI-хранилищем с подтверждением."""

from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Literal

from tools.token_vault.crypto import VaultCryptoError
from tools.token_vault.store import (
    VaultLockedError,
    VaultNotFoundError,
    VaultStore,
    default_vault_dir,
    normalize_category,
    validate_secret_name,
)

ApprovalAction = Literal["get", "set", "delete"]
ApprovalDecision = Literal["allow_once", "allow_session", "deny", "timeout"]

DEFAULT_SESSION_TTL_SEC = 900.0  # 15 минут
DEFAULT_APPROVAL_TIMEOUT_SEC = 120.0
# Общий дедлайн (очередь + ожидание ответа в GUI) меньше HTTP-таймаута клиента (150 с),
# чтобы не показывать диалог и не выполнять действие для уже отвалившегося запроса.
DEFAULT_MAX_TOTAL_WAIT_SEC = 140.0


@dataclass
class ApprovalRequest:
    """Запрос от ИИ на операцию с секретом, ожидающий решения пользователя в GUI."""

    request_id: str
    actor: str
    action: ApprovalAction
    secret_name: str
    category: str = ""
    station: str = ""
    description: str = ""
    reason: str = ""
    value_for_set: str | None = None
    timeout_sec: float = DEFAULT_APPROVAL_TIMEOUT_SEC
    _event: threading.Event = field(default_factory=threading.Event, repr=False)
    decision: ApprovalDecision = "timeout"

    def resolve(self, decision: ApprovalDecision) -> None:
        self.decision = decision
        self._event.set()

    def wait(self) -> ApprovalDecision:
        if not self._event.wait(timeout=self.timeout_sec):
            self.decision = "timeout"
        return self.decision


@dataclass(frozen=True)
class ActiveGrant:
    action: ApprovalAction
    secret_name: str
    expires_at: float
    actor: str

    @property
    def remaining_sec(self) -> int:
        return max(0, int(self.expires_at - time.monotonic()))


class ApprovalManager:
    """Управляет разовыми и 15-минутными разрешениями для ИИ."""

    def __init__(
        self,
        prompt_callback: Callable[[ApprovalRequest], None],
        *,
        session_ttl_sec: float = DEFAULT_SESSION_TTL_SEC,
        approval_timeout_sec: float = DEFAULT_APPROVAL_TIMEOUT_SEC,
        max_total_wait_sec: float = DEFAULT_MAX_TOTAL_WAIT_SEC,
        on_grants_changed: Callable[[], None] | None = None,
        is_unlocked_fn: Callable[[], bool] | None = None,
    ) -> None:
        self._prompt_callback = prompt_callback
        self._session_ttl_sec = session_ttl_sec
        self._approval_timeout_sec = approval_timeout_sec
        self._max_total_wait_sec = max_total_wait_sec
        self._on_grants_changed = on_grants_changed
        self._is_unlocked_fn = is_unlocked_fn
        self._lock = threading.Lock()
        self._prompt_serial_lock = threading.Lock()
        self._cancel_epoch = 0
        self._grants: dict[tuple[ApprovalAction, str], ActiveGrant] = {}
        self._pending: dict[str, ApprovalRequest] = {}

    def _prune_expired_locked(self) -> None:
        now = time.monotonic()
        expired = [k for k, g in self._grants.items() if g.expires_at <= now]
        for k in expired:
            del self._grants[k]

    def list_grants(self) -> list[ActiveGrant]:
        with self._lock:
            self._prune_expired_locked()
            return sorted(self._grants.values(), key=lambda g: (g.action, g.secret_name))

    def revoke_all(self) -> int:
        with self._lock:
            count = len(self._grants)
            self._grants.clear()
        if self._on_grants_changed is not None:
            self._on_grants_changed()
        return count

    def revoke(self, action: ApprovalAction, secret_name: str) -> bool:
        with self._lock:
            removed = self._grants.pop((action, secret_name), None) is not None
        if removed and self._on_grants_changed is not None:
            self._on_grants_changed()
        return removed

    def cancel_all_pending(self, decision: ApprovalDecision = "deny") -> int:
        """Немедленно завершает все ожидающие запросы подтверждения (например, при блокировке)."""
        with self._lock:
            self._cancel_epoch += 1
            pending = list(self._pending.values())
            self._pending.clear()
        for req in pending:
            req.resolve(decision)
        return len(pending)

    def request_approval(
        self,
        *,
        actor: str,
        action: ApprovalAction,
        secret_name: str,
        category: str = "",
        station: str = "",
        description: str = "",
        reason: str = "",
        value_for_set: str | None = None,
    ) -> ApprovalDecision:
        key = (action, secret_name)
        with self._lock:
            self._prune_expired_locked()
            if action == "get":
                grant = self._grants.get(key)
                if grant is not None and grant.expires_at > time.monotonic():
                    return "allow_session"
            epoch_at_entry = self._cancel_epoch

        deadline = time.monotonic() + self._max_total_wait_sec

        with self._prompt_serial_lock:
            remaining_total = deadline - time.monotonic()
            if remaining_total <= 0.0:
                return "timeout"

            with self._lock:
                if self._cancel_epoch != epoch_at_entry or (
                    self._is_unlocked_fn is not None and not self._is_unlocked_fn()
                ):
                    return "deny"
                if action == "get":
                    self._prune_expired_locked()
                    grant = self._grants.get(key)
                    if grant is not None and grant.expires_at > time.monotonic():
                        return "allow_session"

                req = ApprovalRequest(
                    request_id=secrets.token_hex(8),
                    actor=actor,
                    action=action,
                    secret_name=secret_name,
                    category=category,
                    station=station,
                    description=description,
                    reason=reason,
                    value_for_set=value_for_set,
                    timeout_sec=min(self._approval_timeout_sec, remaining_total),
                )
                self._pending[req.request_id] = req

            try:
                self._prompt_callback(req)
                decision = req.wait()
            finally:
                with self._lock:
                    self._pending.pop(req.request_id, None)

        if time.monotonic() > deadline:
            return "timeout"

        if decision == "allow_session":
            if action != "get":
                return "allow_once"
            with self._lock:
                if (
                    self._cancel_epoch != epoch_at_entry
                    or (self._is_unlocked_fn is not None and not self._is_unlocked_fn())
                ):
                    return "deny"
                self._grants[key] = ActiveGrant(
                    action=action,
                    secret_name=secret_name,
                    expires_at=time.monotonic() + self._session_ttl_sec,
                    actor=actor,
                )
            if self._on_grants_changed is not None:
                self._on_grants_changed()
        return decision


def _process_alive(pid: int) -> bool:
    """Проверяет, что процесс ещё жив, не посылая ему сигнал."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        # Отдельный объект WinDLL, чтобы не затирать argtypes у ctypes.windll.kernel32.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        exit_code = wintypes.DWORD(0)
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        kernel32.CloseHandle(handle)
        # STILL_ACTIVE = 259
        return bool(ok) and exit_code.value == 259
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def bridge_info_path(vault_dir: Path | None = None) -> Path:
    base = Path(vault_dir) if vault_dir is not None else default_vault_dir()
    return base / "bridge.json"


def _clean_bridge_text(raw: Any, *, max_len: int | None, default: str = "") -> str:
    text = str(raw if raw is not None else "")
    cleaned = "".join(
        ch
        if (
            ch == "\n"
            or (ord(ch) >= 0x20 and ord(ch) != 0x7F and unicodedata.category(ch) != "Cf")
        )
        else " "
        for ch in text
    ).strip()
    if not cleaned:
        return default
    return cleaned if max_len is None else cleaned[:max_len]


def _clean_bridge_actor(raw: Any) -> str:
    actor = _clean_bridge_text(raw, max_len=64, default="ai").replace("\n", " ").strip() or "ai"
    if actor.lower() == "gui":
        return "bridge:gui"
    return actor


class _VaultHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        server_address: tuple[str, int],
        store: VaultStore,
        approvals: ApprovalManager,
        auth_token: str,
        on_data_changed: Callable[[], None] | None,
    ) -> None:
        self.store = store
        self.approvals = approvals
        self.auth_token = auth_token
        self.on_data_changed = on_data_changed
        self.request_semaphore = threading.BoundedSemaphore(16)
        super().__init__(server_address, _VaultRequestHandler)

    def process_request(self, request, client_address) -> None:  # noqa: ANN001
        if not self.request_semaphore.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.request_semaphore.release()
            raise

    def process_request_thread(self, request, client_address) -> None:  # noqa: ANN001
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_semaphore.release()


class _VaultRequestHandler(BaseHTTPRequestHandler):
    server: _VaultHTTPServer
    timeout = 30.0

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Не засоряем stdout/stderr фоновыми HTTP-логами.
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def _check_auth(self) -> bool:
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if host_hdr:
            host_only = host_hdr.partition(":")[0]
            if host_only not in {"127.0.0.1", "localhost"}:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Недопустимый заголовок Host"})
                return False
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Требуется Bearer-токен моста"})
            return False
        provided = auth[len("Bearer ") :].strip()
        if not hmac.compare_digest(provided, self.server.auth_token):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Неверный токен моста"})
            return False
        return True

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Некорректный Content-Length"})
            return None
        if length <= 0 or length > 256 * 1024:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Пустое или слишком большое тело запроса"})
            return None
        chunks: list[bytes] = []
        remaining = length
        try:
            while remaining > 0:
                chunk = self.rfile.read(remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
        except (OSError, TimeoutError):
            return None
        raw = b"".join(chunks)
        if len(raw) != length:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Неполное тело запроса"})
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Некорректный JSON"})
            return None
        if not isinstance(data, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Ожидался JSON-объект"})
            return None
        return data

    def _notify_changed(self) -> None:
        if self.server.on_data_changed is not None:
            self.server.on_data_changed()

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_auth():
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/v1/status":
            self._send_json(
                HTTPStatus.OK,
                {
                    "running": True,
                    "unlocked": self.server.store.is_unlocked(),
                    "pid": os.getpid(),
                    "active_grants_count": len(self.server.approvals.list_grants()),
                },
            )
            return

        if parsed.path == "/v1/secrets":
            qs = urllib.parse.parse_qs(parsed.query)
            category = qs.get("category", [None])[0]
            station = qs.get("station", [None])[0]
            query = qs.get("query", [None])[0]
            actor = _clean_bridge_actor(qs.get("actor", ["ai"])[0])
            try:
                items = self.server.store.list_secrets(
                    category=category, station=station, query=query
                )
            except VaultLockedError:
                self.server.store.log_audit(
                    actor=actor, action="list", decision="locked", reason="Запрос списка"
                )
                self._notify_changed()
                self._send_json(HTTPStatus.LOCKED, {"error": "Хранилище заблокировано. Разблокируйте GUI."})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self.server.store.log_audit(
                actor=actor,
                action="list",
                decision="ok",
                details=f"count={len(items)}",
            )
            self._notify_changed()
            self._send_json(HTTPStatus.OK, {"secrets": [m.to_dict() for m in items]})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Неизвестный маршрут"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_auth():
            return
        parsed = urllib.parse.urlparse(self.path)
        body = self._read_json_body()
        if body is None:
            return

        if parsed.path == "/v1/secrets/get":
            self._handle_get_secret(body)
        elif parsed.path == "/v1/secrets/set":
            self._handle_set_secret(body)
        elif parsed.path == "/v1/secrets/delete":
            self._handle_delete_secret(body)
        else:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Неизвестный маршрут"})

    def _send_locked(
        self,
        *,
        actor: str,
        action: str,
        secret_name: str,
        reason: str,
        during_approval: bool = False,
    ) -> None:
        self.server.store.log_audit(
            actor=actor,
            action=action,
            secret_name=secret_name,
            reason=reason,
            decision="locked",
        )
        self._notify_changed()
        msg = (
            "Хранилище было заблокировано во время подтверждения"
            if during_approval
            else "Хранилище заблокировано. Разблокируйте GUI."
        )
        self._send_json(HTTPStatus.LOCKED, {"error": msg})

    def _check_approval_outcome(
        self,
        *,
        actor: str,
        action: str,
        secret_name: str,
        reason: str,
        decision: str,
        deny_message: str,
    ) -> bool:
        if not self.server.store.is_unlocked():
            self._send_locked(
                actor=actor,
                action=action,
                secret_name=secret_name,
                reason=reason,
                during_approval=True,
            )
            return False
        if decision not in ("allow_once", "allow_session"):
            self.server.store.log_audit(
                actor=actor,
                action=action,
                secret_name=secret_name,
                reason=reason,
                decision=decision,
            )
            self._notify_changed()
            status = HTTPStatus.GATEWAY_TIMEOUT if decision == "timeout" else HTTPStatus.FORBIDDEN
            msg = (
                "Истекло время ожидания подтверждения пользователя"
                if decision == "timeout"
                else deny_message
            )
            self._send_json(status, {"error": msg, "decision": decision})
            return False
        return True

    def _handle_get_secret(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        reason = _clean_bridge_text(body.get("reason", ""), max_len=500)
        actor = _clean_bridge_actor(body.get("actor", "ai"))
        if not name:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Укажите name"})
            return

        try:
            meta = self.server.store.get_secret_meta(name)
        except VaultLockedError:
            self._send_locked(actor=actor, action="get", secret_name=name, reason=reason)
            return
        except VaultNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return
        except (VaultCryptoError, UnicodeDecodeError) as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        decision = self.server.approvals.request_approval(
            actor=actor,
            action="get",
            secret_name=meta.name,
            category=meta.category,
            station=meta.station,
            description=meta.description,
            reason=reason or "Причина не указана",
        )
        if not self._check_approval_outcome(
            actor=actor,
            action="get",
            secret_name=meta.name,
            reason=reason,
            decision=decision,
            deny_message="Пользователь отклонил запрос доступа к токену",
        ):
            return

        try:
            record = self.server.store.get_secret(meta.name)
        except VaultLockedError:
            self._send_locked(
                actor=actor, action="get", secret_name=meta.name, reason=reason, during_approval=True
            )
            return
        except VaultNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return
        except (VaultCryptoError, UnicodeDecodeError) as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return

        self.server.store.log_audit(
            actor=actor,
            action="get",
            secret_name=record.meta.name,
            reason=reason,
            decision=decision,
        )
        self._notify_changed()
        self._send_json(
            HTTPStatus.OK,
            {
                "secret": {
                    **record.meta.to_dict(),
                    "value": record.value,
                },
                "decision": decision,
            },
        )

    def _handle_set_secret(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        value = body.get("value")
        category = str(body.get("category", "other") or "other").strip() or "other"
        station = _clean_bridge_text(body.get("station", ""), max_len=128)
        description = _clean_bridge_text(body.get("description", ""), max_len=500)
        tags_raw = body.get("tags", [])
        tags = (
            [_clean_bridge_text(t, max_len=64) for t in tags_raw[:20]]
            if isinstance(tags_raw, list)
            else []
        )
        reason = _clean_bridge_text(body.get("reason", ""), max_len=500)
        actor = _clean_bridge_actor(body.get("actor", "ai"))

        if not name or not isinstance(value, str) or not value:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Укажите непустые name и value"})
            return
        try:
            cleaned_name = validate_secret_name(name)
            cleaned_cat = normalize_category(category)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if not self.server.store.is_unlocked():
            self._send_locked(actor=actor, action="set", secret_name=cleaned_name, reason=reason)
            return

        decision = self.server.approvals.request_approval(
            actor=actor,
            action="set",
            secret_name=cleaned_name,
            category=cleaned_cat,
            station=station,
            description=description,
            reason=reason or "Причина не указана",
            value_for_set=value,
        )
        if not self._check_approval_outcome(
            actor=actor,
            action="set",
            secret_name=cleaned_name,
            reason=reason,
            decision=decision,
            deny_message="Пользователь отклонил запись токена",
        ):
            return

        try:
            meta = self.server.store.set_secret(
                name=cleaned_name,
                value=value,
                category=cleaned_cat,
                station=station,
                description=description,
                tags=tags,
                updated_by=actor,
            )
        except VaultLockedError:
            self._send_locked(
                actor=actor,
                action="set",
                secret_name=cleaned_name,
                reason=reason,
                during_approval=True,
            )
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        self.server.approvals.revoke("get", meta.name)
        self.server.store.log_audit(
            actor=actor,
            action="set",
            secret_name=meta.name,
            reason=reason,
            decision=decision,
            details=f"category={meta.category}",
        )
        self._notify_changed()
        self._send_json(HTTPStatus.OK, {"secret": meta.to_dict(), "decision": decision})

    def _handle_delete_secret(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        reason = _clean_bridge_text(body.get("reason", ""), max_len=500)
        actor = _clean_bridge_actor(body.get("actor", "ai"))
        if not name:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Укажите name"})
            return

        try:
            meta = self.server.store.get_secret_meta(name)
        except VaultLockedError:
            self._send_locked(actor=actor, action="delete", secret_name=name, reason=reason)
            return
        except VaultNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return
        except (VaultCryptoError, UnicodeDecodeError) as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        decision = self.server.approvals.request_approval(
            actor=actor,
            action="delete",
            secret_name=meta.name,
            category=meta.category,
            station=meta.station,
            description=meta.description,
            reason=reason or "Причина не указана",
        )
        if not self._check_approval_outcome(
            actor=actor,
            action="delete",
            secret_name=meta.name,
            reason=reason,
            decision=decision,
            deny_message="Пользователь отклонил удаление токена",
        ):
            return

        try:
            deleted = self.server.store.delete_secret(meta.name)
        except VaultLockedError:
            self._send_locked(
                actor=actor,
                action="delete",
                secret_name=meta.name,
                reason=reason,
                during_approval=True,
            )
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if deleted:
            self.server.approvals.revoke("get", meta.name)
        self.server.store.log_audit(
            actor=actor,
            action="delete",
            secret_name=meta.name,
            reason=reason,
            decision=decision,
            details=f"deleted={deleted}",
        )
        self._notify_changed()
        if not deleted:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Токен '{meta.name}' не найден"})
            return
        self._send_json(HTTPStatus.OK, {"deleted": True, "name": meta.name, "decision": decision})


class VaultBridgeServer:
    """Обёртка над локальным HTTP-сервером моста, управляющая bridge.json."""

    def __init__(
        self,
        store: VaultStore,
        approvals: ApprovalManager,
        *,
        on_data_changed: Callable[[], None] | None = None,
    ) -> None:
        self.store = store
        self.approvals = approvals
        self.auth_token = secrets.token_hex(32)
        self._on_data_changed = on_data_changed
        self._httpd: _VaultHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    def start(self) -> int:
        self.store.vault_dir.mkdir(parents=True, exist_ok=True)
        self._httpd = _VaultHTTPServer(
            ("127.0.0.1", 0),
            self.store,
            self.approvals,
            self.auth_token,
            self._on_data_changed,
        )
        self.port = int(self._httpd.server_address[1])
        self._write_bridge_file()
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._remove_bridge_file()

    def _write_bridge_file(self) -> None:
        path = bridge_info_path(self.store.vault_dir)
        payload = {
            "host": "127.0.0.1",
            "port": self.port,
            "token": self.auth_token,
            "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        fd, tmp_raw = tempfile.mkstemp(prefix=".bridge_", suffix=".tmp", dir=path.parent)
        tmp = Path(tmp_raw)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, indent=2))
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def _remove_bridge_file(self) -> None:
        path = bridge_info_path(self.store.vault_dir)
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    path.unlink(missing_ok=True)
        except Exception:
            pass


class VaultBridgeError(RuntimeError):
    """Ошибка взаимодействия MCP-клиента с GUI-хранилищем."""


class VaultBridgeClient:
    """Клиент для MCP-сервера и CLI, обращающийся к запущенному GUI-мосту."""

    def __init__(self, vault_dir: Path | None = None, *, timeout_sec: float = 150.0) -> None:
        self.vault_dir = Path(vault_dir) if vault_dir is not None else default_vault_dir()
        self.timeout_sec = timeout_sec
        # Явно отключаем системный/env прокси, чтобы 127.0.0.1 и Bearer-токен не уходили наружу.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _load_connection(self) -> tuple[str, str]:
        path = bridge_info_path(self.vault_dir)
        if not path.is_file():
            raise VaultBridgeError(
                "GUI-хранилище токенов не запущено. Запустите его командой: "
                "python -m tools.token_vault (или tools/token_vault/run_vault.pyw) и разблокируйте сейф."
            )
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
            host = str(info["host"])
            port = int(info["port"])
            token = str(info["token"])
            pid = int(info["pid"])
        except Exception as exc:
            raise VaultBridgeError(f"Повреждён файл подключения моста {path}") from exc
        if host != "127.0.0.1" or not (1 <= port <= 65535) or not token:
            raise VaultBridgeError(f"Недопустимые параметры подключения моста в {path}")
        if not _process_alive(pid):
            raise VaultBridgeError(
                "GUI-хранилище токенов не запущено: процесс моста уже завершился. "
                "Запустите окно командой python -m tools.token_vault и разблокируйте сейф."
            )
        return f"http://{host}:{port}", token

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        base_url, token = self._load_connection()
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{base_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        try:
            with self._opener.open(req, timeout=self.timeout_sec) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                err_data = json.loads(raw)
                msg = str(err_data.get("error", raw))
            except json.JSONDecodeError:
                msg = raw or str(exc)
            raise VaultBridgeError(msg) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise VaultBridgeError(
                "Не удалось подключиться к GUI-хранилищу токенов. "
                "Убедитесь, что окно LPG Token Vault запущено (python -m tools.token_vault)."
            ) from exc

    def status(self) -> dict[str, Any]:
        return self._request("GET", "/v1/status")

    def list_secrets(
        self,
        *,
        category: str | None = None,
        station: str | None = None,
        query: str | None = None,
        actor: str = "ai",
    ) -> list[dict[str, Any]]:
        params: dict[str, str] = {"actor": actor}
        if category:
            params["category"] = category
        if station:
            params["station"] = station
        if query:
            params["query"] = query
        qs = urllib.parse.urlencode(params)
        res = self._request("GET", f"/v1/secrets?{qs}")
        return list(res.get("secrets", []))

    def get_secret(self, *, name: str, reason: str, actor: str = "ai") -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/secrets/get",
            {"name": name, "reason": reason, "actor": actor},
        )

    def set_secret(
        self,
        *,
        name: str,
        value: str,
        category: str = "other",
        station: str = "",
        description: str = "",
        tags: list[str] | None = None,
        reason: str = "",
        actor: str = "ai",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/secrets/set",
            {
                "name": name,
                "value": value,
                "category": category,
                "station": station,
                "description": description,
                "tags": tags or [],
                "reason": reason,
                "actor": actor,
            },
        )

    def delete_secret(self, *, name: str, reason: str, actor: str = "ai") -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/secrets/delete",
            {"name": name, "reason": reason, "actor": actor},
        )


def check_existing_bridge(vault_dir: Path | None = None) -> dict[str, Any] | None:
    """Проверяет, запущен ли уже живой GUI-мост для данного каталога хранилища."""
    client = VaultBridgeClient(vault_dir=vault_dir, timeout_sec=1.0)
    try:
        info = client.status()
    except VaultBridgeError:
        return None
    return info if info.get("running") else None
