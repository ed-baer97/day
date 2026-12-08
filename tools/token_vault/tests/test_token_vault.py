"""Тесты локального хранилища токенов: криптография, SQLite, мост подтверждений и MCP."""

from __future__ import annotations

import io
import json
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tools.token_vault.bridge import (
    ApprovalDecision,
    ApprovalManager,
    ApprovalRequest,
    VaultBridgeClient,
    VaultBridgeError,
    VaultBridgeServer,
    check_existing_bridge,
)
from tools.token_vault.crypto import (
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
from tools.token_vault.mcp_server import VaultMcpServer, _read_message
from tools.token_vault.store import VaultLockedError, VaultNotFoundError, VaultStore


def test_crypto_aes_gcm_and_dek_wrap() -> None:
    dek = generate_dek()
    salt = generate_salt()
    wrapped = wrap_dek_with_password(dek, "StrongPass!123", salt)
    assert unwrap_dek_with_password(wrapped, "StrongPass!123", salt) == dek

    with pytest.raises(VaultCryptoError):
        unwrap_dek_with_password(wrapped, "WrongPass", salt)

    nonce, ct = encrypt_bytes(dek, b"secret-token-value", aad=b"shelly/agzs-01/tank-1")
    assert decrypt_bytes(dek, nonce, ct, aad=b"shelly/agzs-01/tank-1") == b"secret-token-value"
    with pytest.raises(VaultCryptoError):
        decrypt_bytes(dek, nonce, ct, aad=b"shelly/agzs-02/tank-1")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI only")
def test_windows_dpapi_roundtrip() -> None:
    assert dpapi_available() is True
    raw = generate_dek()
    protected = dpapi_protect(raw)
    assert dpapi_unprotect(protected) == raw


def test_vault_store_lifecycle_and_dotenv_import(tmp_path: Path) -> None:
    store = VaultStore(vault_dir=tmp_path)
    assert not store.exists()

    store.initialize("master-pass-123", enable_dpapi=dpapi_available())
    assert store.exists()
    assert store.is_unlocked()
    if dpapi_available():
        assert store.has_dpapi()

    store.set_secret(
        name="shelly/agzs-01/tank-1",
        value="tok-shelly-abc",
        category="shelly",
        station="АГЗС-01",
        description="Датчик резервуара 1",
        tags=("shelly", "tank-1"),
    )
    store.set_secret(
        name="server/auth_secret",
        value="super-secret-jwt-key",
        category="central_server",
        description="Секрет подписи",
    )

    all_items = store.list_secrets()
    assert len(all_items) == 2
    assert len(store.list_secrets(category="shelly")) == 1
    assert len(store.list_secrets(station="АГЗС-01")) == 1
    assert len(store.list_secrets(query="резервуара")) == 1

    rec = store.get_secret("shelly/agzs-01/tank-1")
    assert rec.value == "tok-shelly-abc"
    assert rec.meta.tags == ("shelly", "tank-1")

    # Импорт .env (change-me пропускается)
    env_file = tmp_path / "prod.env"
    env_file.write_text(
        "POSTGRES_PASSWORD=change-me\n"
        "INGEST_TOKEN=real-ingest-token-99\n"
        "# comment\n"
        "GPS_INGEST_TOKEN=gps-token-42\n",
        encoding="utf-8",
    )
    imported = store.import_dotenv(env_file)
    assert imported == ["server/ingest_token", "server/gps_ingest_token"]
    assert store.get_secret("server/ingest_token").value == "real-ingest-token-99"

    # Блокировка и смена пароля
    store.lock()
    assert not store.is_unlocked()
    with pytest.raises(VaultLockedError):
        store.list_secrets()

    assert not store.unlock_with_password("wrong-pass")
    if dpapi_available():
        assert store.unlock_with_dpapi()
        store.lock()

    store.change_password("master-pass-123", "new-master-456")
    store.lock()
    assert not store.unlock_with_password("master-pass-123")
    assert store.unlock_with_password("new-master-456")
    assert store.get_secret("shelly/agzs-01/tank-1").value == "tok-shelly-abc"

    assert store.delete_secret("server/gps_ingest_token") is True
    with pytest.raises(VaultNotFoundError):
        store.get_secret("server/gps_ingest_token")


def test_bridge_approvals_session_and_mcp_server(tmp_path: Path) -> None:
    store = VaultStore(vault_dir=tmp_path)
    store.initialize("master-pass-1", enable_dpapi=False)
    store.set_secret(
        name="shelly/agzs-02/tank-1",
        value="shelly-secret-xyz",
        category="shelly",
        station="АГЗС-02",
        description="Уровень газа",
    )

    decisions: list[ApprovalDecision] = []
    prompts: list[ApprovalRequest] = []

    def fake_prompt(req: ApprovalRequest) -> None:
        prompts.append(req)
        req.resolve(decisions.pop(0))

    approvals = ApprovalManager(prompt_callback=fake_prompt, session_ttl_sec=60.0)
    server = VaultBridgeServer(store, approvals)
    port = server.start()
    try:
        client = VaultBridgeClient(vault_dir=tmp_path, timeout_sec=10.0)
        mcp = VaultMcpServer(client)

        # 1. MCP initialize & tools/list
        init_resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
        )
        assert init_resp is not None
        assert init_resp["result"]["serverInfo"]["name"] == "lpg-token-vault"

        list_tools = mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert list_tools is not None
        tool_names = {t["name"] for t in list_tools["result"]["tools"]}
        assert tool_names == {"vault_status", "vault_list", "vault_get", "vault_set", "vault_delete"}

        # 2. Неавторизованный прямой HTTP-запрос отклонён
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/status",
            headers={"Authorization": "Bearer wrong-token"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5)
        assert exc_info.value.code == 401

        # 3. vault_list не раскрывает значения
        list_resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "vault_list", "arguments": {}}}
        )
        assert list_resp is not None
        assert list_resp["result"]["isError"] is False
        listed = json.loads(list_resp["result"]["content"][0]["text"])
        assert listed["count"] == 1
        assert "value" not in listed["secrets"][0]

        # 4. Отказ пользователя -> isError=True, значение не утекает
        decisions.append("deny")
        deny_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "vault_get",
                    "arguments": {"name": "shelly/agzs-02/tank-1", "reason": "Тест отказа"},
                },
            }
        )
        assert deny_resp is not None
        assert deny_resp["result"]["isError"] is True
        assert "shelly-secret-xyz" not in deny_resp["result"]["content"][0]["text"]

        # 5. Разрешение на сессию (15 мин) -> второй запрос без повторного окна
        decisions.append("allow_session")
        ok1 = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "vault_get",
                    "arguments": {"name": "shelly/agzs-02/tank-1", "reason": "Прошивка Shelly"},
                },
            }
        )
        assert ok1 is not None and ok1["result"]["isError"] is False
        assert json.loads(ok1["result"]["content"][0]["text"])["secret"]["value"] == "shelly-secret-xyz"
        prompt_count_after_first = len(prompts)

        ok2 = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "vault_get",
                    "arguments": {"name": "shelly/agzs-02/tank-1", "reason": "Повторный запрос"},
                },
            }
        )
        assert ok2 is not None and ok2["result"]["isError"] is False
        assert len(prompts) == prompt_count_after_first  # повторный диалог не открывался

        # После отзыва разрешений снова запрашивает подтверждение
        assert approvals.revoke_all() == 1
        decisions.append("allow_once")
        client.get_secret(name="shelly/agzs-02/tank-1", reason="После отзыва")
        assert len(prompts) == prompt_count_after_first + 1

        # 6. Запись и удаление через MCP
        decisions.append("allow_once")
        set_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "vault_set",
                    "arguments": {
                        "name": "station/agzs-02/edge_token",
                        "value": "edge-tok-777",
                        "category": "station_edge",
                        "station": "АГЗС-02",
                        "reason": "Настройка нового узла",
                    },
                },
            }
        )
        assert set_resp is not None and set_resp["result"]["isError"] is False
        assert store.get_secret("station/agzs-02/edge_token").value == "edge-tok-777"

        decisions.append("allow_once")
        del_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "vault_delete",
                    "arguments": {"name": "station/agzs-02/edge_token", "reason": "Ротация"},
                },
            }
        )
        assert del_resp is not None and del_resp["result"]["isError"] is False

        # 7. Заблокированный сейф возвращает ошибку
        store.lock()
        with pytest.raises(VaultBridgeError, match="заблокировано"):
            client.get_secret(name="shelly/agzs-02/tank-1", reason="Проверка блокировки")

        # Аудит зафиксировал операции
        audit = store.list_audit(limit=50)
        actions = {a.action for a in audit}
        assert {"list", "get", "set", "delete"}.issubset(actions)
    finally:
        server.stop()


def test_corrupted_base64_and_dpapi_handling(tmp_path: Path) -> None:
    salt = generate_salt()
    with pytest.raises(VaultCryptoError):
        unwrap_dek_with_password("!!!not-valid-b64!!!", "pass", salt)

    if dpapi_available():
        with pytest.raises(VaultCryptoError):
            dpapi_unprotect("!!!not-valid-b64!!!")

    dek = generate_dek()
    with pytest.raises(VaultCryptoError):
        decrypt_bytes(dek, b"short", b"ciphertext")

    store = VaultStore(vault_dir=tmp_path)
    store.initialize("master-pass-9", enable_dpapi=False)
    store.lock()
    with store._db_session() as conn:
        store._set_meta(conn, "wrapped_dek_dpapi", "!!!broken-base64!!!")
    assert store.unlock_with_dpapi() is False


def test_lock_during_approval_and_cancel_pending(tmp_path: Path) -> None:
    store = VaultStore(vault_dir=tmp_path)
    store.initialize("master-pass-2", enable_dpapi=False)
    store.set_secret(
        name="server/auth_secret",
        value="top-secret-auth",
        category="central_server",
        description="Auth key",
    )

    # 1. Блокировка сейфа во время открытого диалога не выдаёт токен и не сохраняет грант
    def lock_then_allow(req: ApprovalRequest) -> None:
        store.lock()
        req.resolve("allow_session")

    approvals = ApprovalManager(
        prompt_callback=lock_then_allow,
        session_ttl_sec=60.0,
        is_unlocked_fn=store.is_unlocked,
    )
    server = VaultBridgeServer(store, approvals)
    server.start()
    try:
        client = VaultBridgeClient(vault_dir=tmp_path, timeout_sec=5.0)
        with pytest.raises(VaultBridgeError, match="заблокировано"):
            client.get_secret(name="server/auth_secret", reason="Проверка блокировки")
        assert approvals.list_grants() == []
    finally:
        server.stop()

    # 2. cancel_all_pending мгновенно разблокирует ожидающий поток
    assert store.unlock_with_password("master-pass-2") is True
    prompt_shown = threading.Event()

    def slow_prompt(_req: ApprovalRequest) -> None:
        prompt_shown.set()

    approvals2 = ApprovalManager(
        prompt_callback=slow_prompt,
        approval_timeout_sec=120.0,
        is_unlocked_fn=store.is_unlocked,
    )
    server2 = VaultBridgeServer(store, approvals2)
    server2.start()
    errors: list[Exception] = []

    def worker() -> None:
        try:
            VaultBridgeClient(vault_dir=tmp_path, timeout_sec=10.0).get_secret(
                name="server/auth_secret",
                reason="Ожидание отмены",
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        t = threading.Thread(target=worker)
        t.start()
        assert prompt_shown.wait(timeout=3.0)
        cancelled = approvals2.cancel_all_pending("deny")
        assert cancelled == 1
        t.join(timeout=3.0)
        assert not t.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], VaultBridgeError)
    finally:
        server2.stop()


def test_validation_before_prompt_and_proxy_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = VaultStore(vault_dir=tmp_path)
    store.initialize("master-pass-3", enable_dpapi=False)
    prompts: list[ApprovalRequest] = []

    def fail_if_called(req: ApprovalRequest) -> None:
        prompts.append(req)
        req.resolve("deny")

    approvals = ApprovalManager(prompt_callback=fail_if_called, is_unlocked_fn=store.is_unlocked)
    server = VaultBridgeServer(store, approvals)
    server.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")

        client = VaultBridgeClient(vault_dir=tmp_path, timeout_sec=5.0)
        mcp = VaultMcpServer(client)

        status = client.status()
        assert status["running"] is True
        assert check_existing_bridge(tmp_path) is not None

        # Невалидное имя в vault_set не должно открывать окно подтверждения
        bad_set = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "vault_set",
                    "arguments": {
                        "name": "bad name!",
                        "value": "val",
                        "category": "shelly",
                        "reason": "Проверка валидации",
                    },
                },
            }
        )
        assert bad_set is not None and bad_set["result"]["isError"] is True
        assert prompts == []

        # Удаление несуществующего ключа не должно открывать окно подтверждения
        missing_del = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "vault_delete",
                    "arguments": {"name": "shelly/missing", "reason": "Удаление"},
                },
            }
        )
        assert missing_del is not None and missing_del["result"]["isError"] is True
        assert prompts == []

        # Пустые или отсутствующие аргументы в MCP дают понятную ошибку валидации
        empty_get = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "vault_get", "arguments": {"name": None, "reason": "  "}},
            }
        )
        assert empty_get is not None and empty_get["result"]["isError"] is True
        assert prompts == []
    finally:
        server.stop()


def test_dotenv_export_chunked_mcp_read_and_no_db_handle_leak(tmp_path: Path) -> None:
    vault_dir = tmp_path / "vault_data"
    store = VaultStore(vault_dir=vault_dir)
    store.initialize("master-pass-4", enable_dpapi=False)

    env_file = tmp_path / "extra.env"
    env_file.write_text(
        "export AUTH_SECRET=\"my-auth-secret\"\n"
        "BAD KEY=ignored\n"
        "export INGEST_TOKEN=tok-123\n",
        encoding="utf-8",
    )
    imported = store.import_dotenv(env_file)
    assert imported == ["server/auth_secret", "server/ingest_token"]
    assert store.get_secret("server/auth_secret").value == "my-auth-secret"

    # Все соединения к vault.db закрыты -> каталог удаляется на Windows без PermissionError
    shutil.rmtree(vault_dir)
    assert not vault_dir.exists()

    # Чтение большого (>8 КБ) JSON-RPC сообщения с фрагментацией по 1024 байта
    large_secret = "A" * 10_000
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "vault_set", "arguments": {"value": large_secret}},
        }
    ).encode("utf-8")
    raw_msg = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload

    class _ChunkedStream:
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def readline(self) -> bytes:
            return self._buf.readline()

        def read(self, n: int) -> bytes:
            return self._buf.read(min(n, 1024))

    parsed, framed = _read_message(_ChunkedStream(raw_msg))  # type: ignore[arg-type]
    assert framed is True
    assert parsed is not None
    assert parsed["params"]["arguments"]["value"] == large_secret


def test_session_grants_only_for_get_and_revoked_on_write(tmp_path: Path) -> None:
    store = VaultStore(vault_dir=tmp_path)
    store.initialize("master-pass-5", enable_dpapi=False)
    store.set_secret(
        name="shelly/agzs-03/tank-1",
        value="initial-val",
        category="shelly",
        station="АГЗС-03",
    )

    prompts: list[ApprovalRequest] = []

    def always_session(req: ApprovalRequest) -> None:
        prompts.append(req)
        req.resolve("allow_session")

    approvals = ApprovalManager(
        prompt_callback=always_session,
        session_ttl_sec=60.0,
        is_unlocked_fn=store.is_unlocked,
    )
    server = VaultBridgeServer(store, approvals)
    server.start()
    try:
        client = VaultBridgeClient(vault_dir=tmp_path, timeout_sec=5.0)
        mcp = VaultMcpServer(client)

        # 1. allow_session на set не создаёт грант и не пропускает второй set без окна
        res1 = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "vault_set",
                    "arguments": {
                        "name": "shelly/agzs-03/tank-1",
                        "value": "updated-1",
                        "category": "shelly",
                        "reason": "Тест set 1",
                    },
                },
            }
        )
        assert res1 is not None and res1["result"]["isError"] is False
        assert json.loads(res1["result"]["content"][0]["text"])["secret"]["category"] == "shelly"
        assert approvals.list_grants() == []

        # Опциональный category в vault_set -> по умолчанию "other"
        res2 = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "vault_set",
                    "arguments": {
                        "name": "other/temp_key",
                        "value": "val-other",
                        "reason": "Без category",
                    },
                },
            }
        )
        assert res2 is not None and res2["result"]["isError"] is False
        assert json.loads(res2["result"]["content"][0]["text"])["secret"]["category"] == "other"
        assert approvals.list_grants() == []
        assert len(prompts) == 2

        # Повторный set для того же ключа снова открывает окно
        res3 = client.set_secret(
            name="shelly/agzs-03/tank-1",
            value="updated-2",
            category="shelly",
            reason="Тест set 2",
        )
        assert res3["decision"] == "allow_once"
        assert len(prompts) == 3

        # 2. Грант на get создаётся, но при перезаписи через set отзывается
        got1 = client.get_secret(name="shelly/agzs-03/tank-1", reason="Чтение 1")
        assert got1["secret"]["value"] == "updated-2"
        assert len(approvals.list_grants()) == 1
        assert len(prompts) == 4

        # Перезапись через set отзывает грант на get
        client.set_secret(
            name="shelly/agzs-03/tank-1",
            value="updated-3",
            category="shelly",
            reason="Перезапись",
        )
        assert approvals.list_grants() == []
        assert len(prompts) == 5

        # Следующий get снова запрашивает подтверждение
        got2 = client.get_secret(name="shelly/agzs-03/tank-1", reason="Чтение 2")
        assert got2["secret"]["value"] == "updated-3"
        assert len(prompts) == 6
    finally:
        server.stop()


def test_parallel_get_requests_serialize_and_reuse_session_grant(tmp_path: Path) -> None:
    store = VaultStore(vault_dir=tmp_path)
    store.initialize("master-pass-6", enable_dpapi=False)
    store.set_secret(name="shelly/agzs-04/tank-1", value="parallel-val", category="shelly")

    prompts: list[ApprovalRequest] = []
    prompt_lock = threading.Lock()

    def slow_session_prompt(req: ApprovalRequest) -> None:
        with prompt_lock:
            prompts.append(req)
        time.sleep(0.08)
        req.resolve("allow_session")

    approvals = ApprovalManager(
        prompt_callback=slow_session_prompt,
        session_ttl_sec=60.0,
        is_unlocked_fn=store.is_unlocked,
    )
    server = VaultBridgeServer(store, approvals)
    server.start()
    results: list[str] = []
    res_lock = threading.Lock()

    def worker() -> None:
        data = VaultBridgeClient(vault_dir=tmp_path, timeout_sec=5.0).get_secret(
            name="shelly/agzs-04/tank-1",
            reason="Параллельное чтение",
        )
        with res_lock:
            results.append(data["secret"]["value"])

    try:
        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        assert results == ["parallel-val", "parallel-val"]
        assert len(prompts) == 1
    finally:
        server.stop()


def test_change_password_locked_vault_dotenv_quotes_and_bad_jsonrpc_params(tmp_path: Path) -> None:
    store = VaultStore(vault_dir=tmp_path)
    store.initialize("old-pass-123", enable_dpapi=False)

    env_file = tmp_path / "quotes.env"
    env_file.write_text(
        "PASS_WITH_QUOTE=\"ab'cd'\"\n"
        "TOKEN_COMMENT=abc123 # inline comment\n",
        encoding="utf-8",
    )
    imported = store.import_dotenv(env_file)
    assert imported == ["server/pass_with_quote", "server/token_comment"]
    assert store.get_secret("server/pass_with_quote").value == "ab'cd'"
    assert store.get_secret("server/token_comment").value == "abc123"

    # Блокируем сейф: change_password не должен его разблокировать или писать ложный unlock
    store.lock()
    with pytest.raises(VaultCryptoError):
        store.change_password("wrong-pass", "new-pass-456")
    assert not store.is_unlocked()

    store.change_password("old-pass-123", "new-pass-456")
    assert not store.is_unlocked()
    assert store.unlock_with_password("new-pass-456") is True

    audit = store.list_audit(limit=20)
    # Последний успешный unlock — только явный unlock_with_password, а не из change_password
    unlock_entries = [a for a in audit if a.action == "unlock"]
    assert len(unlock_entries) == 1
    assert any(a.action == "change_password" and a.decision == "ok" for a in audit)
    assert any(a.action == "change_password" and a.decision == "denied" for a in audit)

    # Устойчивость MCP-сервера к params: [] и неверному формату аргументов
    mcp = VaultMcpServer(VaultBridgeClient(vault_dir=tmp_path, timeout_sec=1.0))
    resp_list = mcp.handle_request({"jsonrpc": "2.0", "id": 21, "method": "tools/list", "params": []})  # type: ignore[dict-item]
    assert resp_list is not None and "tools" in resp_list["result"]

    resp_bad_args = mcp.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 22,
            "method": "tools/call",
            "params": {"name": "vault_get", "arguments": ["bad"]},
        }
    )
    assert resp_bad_args is not None and resp_bad_args["result"]["isError"] is True


def test_password_policy_stored_kdf_and_legacy_meta(tmp_path: Path) -> None:
    import sqlite3

    from tools.token_vault.store import MIN_MASTER_PASSWORD_LEN, kdf_params_from_meta

    store = VaultStore(vault_dir=tmp_path)
    with pytest.raises(ValueError, match=str(MIN_MASTER_PASSWORD_LEN)):
        store.initialize("elevenchars")
    assert not store.exists()

    store.initialize("master-pass-123", enable_dpapi=False)
    with sqlite3.connect(store.db_path) as conn:
        meta = dict(conn.execute("SELECT key, value FROM vault_meta"))
    assert meta["kdf_n"] == "32768"
    assert meta["kdf_r"] == "8"
    assert meta["kdf_p"] == "1"
    assert kdf_params_from_meta({"kdf_n": None, "kdf_r": None, "kdf_p": None}) == (2**15, 8, 1)

    with sqlite3.connect(store.db_path) as conn:
        conn.execute("DELETE FROM vault_meta WHERE key IN ('kdf_n', 'kdf_r', 'kdf_p')")
    store.lock()
    assert store.unlock_with_password("master-pass-123") is True

    with pytest.raises(ValueError, match=str(MIN_MASTER_PASSWORD_LEN)):
        store.change_password("master-pass-123", "short-pass")


def test_bridge_client_rejects_dead_pid(tmp_path: Path) -> None:
    info_path = tmp_path / "bridge.json"
    info_path.write_text(
        json.dumps(
            {"host": "127.0.0.1", "port": 9, "token": "dead-token", "pid": 2_147_483_647}
        ),
        encoding="utf-8",
    )
    client = VaultBridgeClient(vault_dir=tmp_path, timeout_sec=1.0)
    with pytest.raises(VaultBridgeError, match="завершился"):
        client.status()


def test_approval_manager_drops_expired_queued_request_and_idle_lock_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.token_vault.gui import DEFAULT_IDLE_LOCK_MINUTES, idle_lock_seconds_from_env

    # 1. Проверка парсера таймаута автоблокировки GUI
    monkeypatch.delenv("LPG_VAULT_IDLE_LOCK_MINUTES", raising=False)
    assert idle_lock_seconds_from_env() == DEFAULT_IDLE_LOCK_MINUTES * 60.0
    monkeypatch.setenv("LPG_VAULT_IDLE_LOCK_MINUTES", "0")
    assert idle_lock_seconds_from_env() == 0.0
    monkeypatch.setenv("LPG_VAULT_IDLE_LOCK_MINUTES", "15")
    assert idle_lock_seconds_from_env() == 900.0
    monkeypatch.setenv("LPG_VAULT_IDLE_LOCK_MINUTES", "not-a-number")
    assert idle_lock_seconds_from_env() == DEFAULT_IDLE_LOCK_MINUTES * 60.0

    # 2. Если 1-й запрос долго держит очередь и у 2-го истекает max_total_wait_sec,
    # 2-й запрос возвращает timeout, НЕ открывает окно и НЕ создаёт session grant.
    first_entered = threading.Event()
    release_first = threading.Event()
    prompted: list[str] = []

    def on_prompt(req: ApprovalRequest) -> None:
        prompted.append(req.secret_name)
        if req.secret_name == "first/key":
            first_entered.set()
            release_first.wait(timeout=2.0)
            req.resolve("allow_once")
        else:
            req.resolve("allow_session")

    mgr = ApprovalManager(
        prompt_callback=on_prompt,
        approval_timeout_sec=5.0,
        max_total_wait_sec=0.15,
    )
    results: dict[str, str] = {}

    def run_first() -> None:
        results["first"] = mgr.request_approval(actor="ai", action="set", secret_name="first/key")

    def run_second() -> None:
        assert first_entered.wait(timeout=2.0)
        results["second"] = mgr.request_approval(actor="ai", action="get", secret_name="second/key")

    t1 = threading.Thread(target=run_first)
    t2 = threading.Thread(target=run_second)
    t1.start()
    t2.start()
    time.sleep(0.25)
    release_first.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert results["first"] == "timeout"
    assert results["second"] == "timeout"
    assert prompted == ["first/key"]
    assert mgr.list_grants() == []


