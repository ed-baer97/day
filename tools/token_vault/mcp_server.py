"""Zero-dependency JSON-RPC 2.0 MCP stdio server for LPG Token Vault."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, BinaryIO

os.environ.setdefault("PYTHONUTF8", "1")

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.token_vault import VALID_CATEGORIES, __version__  # noqa: E402
from tools.token_vault.bridge import VaultBridgeClient, VaultBridgeError  # noqa: E402

_SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
_CATEGORIES_LIST = sorted(VALID_CATEGORIES)

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "vault_status",
        "description": (
            "Проверить статус локального GUI-хранилища LPG Token Vault "
            "(запущено ли окно, разблокирован ли сейф, сколько активных разрешений)."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "vault_list",
        "description": (
            "Получить список имён и метаданных токенов/секретов (категория, АГЗС, описание, теги) "
            "БЕЗ раскрытия самих значений секретов."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": _CATEGORIES_LIST,
                    "description": "Фильтр по категории секрета.",
                },
                "station": {
                    "type": "string",
                    "description": "Фильтр по названию/коду заправки (АГЗС).",
                },
                "query": {
                    "type": "string",
                    "description": "Поиск по имени, описанию, АГЗС или тегам.",
                },
            },
        },
    },
    {
        "name": "vault_get",
        "description": (
            "Запросить значение токена или секрета из локального хранилища. "
            "Открывает всплывающее окно подтверждения в GUI у пользователя "
            "(если нет активного 15-минутного разрешения). Всегда указывайте понятную причину (reason)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Точное имя ключа (например, shelly/agzs-01/tank-1 или server/auth_secret).",
                },
                "reason": {
                    "type": "string",
                    "description": "Зачем именно нужен этот токен прямо сейчас (показывается пользователю в диалоге).",
                },
            },
            "required": ["name", "reason"],
        },
    },
    {
        "name": "vault_set",
        "description": (
            "Создать или обновить токен/секрет в локальном хранилище. "
            "Всегда требует подтверждения пользователя во всплывающем окне GUI."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Имя ключа (латиница, цифры, . _ : / -), например shelly/agzs-01/tank-1.",
                },
                "value": {
                    "type": "string",
                    "description": "Значение токена или секрета.",
                },
                "category": {
                    "type": "string",
                    "enum": _CATEGORIES_LIST,
                    "default": "other",
                    "description": "Категория: central_server, station_edge, shelly, vps_ssh, other.",
                },
                "station": {
                    "type": "string",
                    "default": "",
                    "description": "Заправка (АГЗС), если токен относится к конкретной станции.",
                },
                "description": {
                    "type": "string",
                    "default": "",
                    "description": "Краткое пояснение назначения токена.",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Необязательные теги.",
                },
                "reason": {
                    "type": "string",
                    "description": "Причина создания или изменения токена (показывается пользователю).",
                },
            },
            "required": ["name", "value", "category", "reason"],
        },
    },
    {
        "name": "vault_delete",
        "description": (
            "Удалить токен/секрет из локального хранилища. "
            "Требует явного подтверждения пользователя в GUI."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Имя удаляемого ключа."},
                "reason": {"type": "string", "description": "Причина удаления (показывается пользователю)."},
            },
            "required": ["name", "reason"],
        },
    },
]


def _read_message(stream: BinaryIO) -> tuple[dict[str, Any] | None, bool]:
    """Читает JSON-RPC сообщение (Content-Length framing или NDJSON)."""
    while True:
        first = stream.readline()
        if not first:
            return None, False
        stripped = first.strip()
        if not stripped:
            continue
        if stripped.startswith(b"{"):
            return json.loads(stripped.decode("utf-8")), False

        headers: dict[str, str] = {}
        line = first
        while line and line.strip():
            decoded = line.decode("ascii", errors="ignore")
            if ":" in decoded:
                k, v = decoded.split(":", 1)
                headers[k.strip().lower()] = v.strip()
            line = stream.readline()
        try:
            length = int(headers.get("content-length", "0"))
        except ValueError:
            return None, True
        if length <= 0:
            return None, True
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = stream.read(remaining)
            if not chunk:
                return None, True
            chunks.append(chunk)
            remaining -= len(chunk)
        return json.loads(b"".join(chunks).decode("utf-8")), True


def _write_message(stream: BinaryIO, payload: dict[str, Any], *, framed: bool) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stream.write(header + raw)
    else:
        stream.write(raw + b"\n")
    stream.flush()


class VaultMcpServer:
    """Обработчик JSON-RPC 2.0 запросов для LPG Token Vault."""

    def __init__(self, client: VaultBridgeClient, *, actor: str = "ai-mcp") -> None:
        self.client = client
        self.actor = actor

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(req, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
        method = req.get("method")
        req_id = req.get("id")
        raw_params = req.get("params")
        params = raw_params if isinstance(raw_params, dict) else {}

        # Уведомления без id не требуют ответа
        if req_id is None:
            return None

        try:
            if method == "initialize":
                requested_ver = str(params.get("protocolVersion", ""))
                proto = (
                    requested_ver
                    if requested_ver in _SUPPORTED_PROTOCOL_VERSIONS
                    else _SUPPORTED_PROTOCOL_VERSIONS[0]
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": proto,
                        "capabilities": {"tools": {}},
                        "serverInfo": {
                            "name": "lpg-token-vault",
                            "version": __version__,
                        },
                    },
                }

            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _TOOLS}}

            if method == "tools/call":
                tool_name = str(params.get("name", ""))
                tool_args = params.get("arguments")
                if tool_args is None:
                    tool_args = {}
                if not isinstance(tool_args, dict):
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": "Аргументы инструмента должны быть JSON-объектом"}],
                            "isError": True,
                        },
                    }
                try:
                    data = self._call_tool(tool_name, tool_args)
                    text = json.dumps(data, ensure_ascii=False, indent=2)
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": text}],
                            "isError": False,
                        },
                    }
                except (VaultBridgeError, ValueError, KeyError) as exc:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": str(exc)}],
                            "isError": True,
                        },
                    }

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    @staticmethod
    def _require_str(args: dict[str, Any], key: str, *, preserve_raw: bool = False) -> str:
        val = args.get(key)
        if not isinstance(val, str):
            raise ValueError(f"Параметр '{key}' обязателен и должен быть строкой")
        if preserve_raw:
            if len(val) == 0:
                raise ValueError(f"Параметр '{key}' не может быть пустым")
            return val
        cleaned = val.strip()
        if not cleaned:
            raise ValueError(f"Параметр '{key}' обязателен и не может быть пустым")
        return cleaned

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "vault_status":
            return self.client.status()
        if name == "vault_list":
            items = self.client.list_secrets(
                category=args.get("category"),
                station=args.get("station"),
                query=args.get("query"),
                actor=self.actor,
            )
            return {"count": len(items), "secrets": items}
        if name == "vault_get":
            return self.client.get_secret(
                name=self._require_str(args, "name"),
                reason=self._require_str(args, "reason"),
                actor=self.actor,
            )
        if name == "vault_set":
            tags_raw = args.get("tags")
            tags = [str(t) for t in tags_raw] if isinstance(tags_raw, list) else []
            raw_cat = args.get("category")
            if raw_cat is None or (isinstance(raw_cat, str) and not raw_cat.strip()):
                category = "other"
            else:
                category = self._require_str(args, "category")
            return self.client.set_secret(
                name=self._require_str(args, "name"),
                value=self._require_str(args, "value", preserve_raw=True),
                category=category,
                station=str(args.get("station") or ""),
                description=str(args.get("description") or ""),
                tags=tags,
                reason=self._require_str(args, "reason"),
                actor=self.actor,
            )
        if name == "vault_delete":
            return self.client.delete_secret(
                name=self._require_str(args, "name"),
                reason=self._require_str(args, "reason"),
                actor=self.actor,
            )
        raise ValueError(f"Unknown tool: {name}")


def run_mcp_server(vault_dir: Path | None = None) -> None:
    """Запускает stdio MCP-цикл, резервируя stdout строго под JSON-RPC."""
    raw_in = sys.stdin.buffer
    raw_out = sys.stdout.buffer
    sys.stdout = sys.stderr
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    client = VaultBridgeClient(vault_dir=vault_dir)
    server = VaultMcpServer(client)

    while True:
        try:
            req, framed = _read_message(raw_in)
        except Exception as exc:
            print(f"[token_vault.mcp] malformed input: {exc}", file=sys.stderr)
            break
        if req is None:
            break
        resp = server.handle_request(req)
        if resp is not None:
            _write_message(raw_out, resp, framed=framed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="LPG Token Vault MCP stdio server")
    parser.add_argument("--vault-dir", type=Path, default=None, help="Каталог хранилища")
    parsed, _ = parser.parse_known_args()
    run_mcp_server(vault_dir=parsed.vault_dir)
