"""CLI-точка входа для LPG Token Vault (GUI, MCP-сервер и быстрые команды)."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from tools.token_vault import VALID_CATEGORIES, __version__
from tools.token_vault.bridge import VaultBridgeClient, VaultBridgeError
from tools.token_vault.mcp_server import run_mcp_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.token_vault",
        description="LPG Token Vault — локальное зашифрованное хранилище токенов проекта",
    )
    parser.add_argument("--version", action="version", version=f"lpg-token-vault {__version__}")
    parser.add_argument(
        "--vault-dir",
        type=Path,
        default=None,
        help="Каталог хранилища (по умолчанию %LOCALAPPDATA%\\lpg-token-vault)",
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("gui", help="Открыть графический интерфейс хранилища (действие по умолчанию)")
    sub.add_parser("mcp", help="Запустить MCP stdio-сервер для подключения ИИ")
    sub.add_parser("status", help="Проверить статус запущенного GUI-хранилища")

    p_list = sub.add_parser("list", help="Показать список токенов (без значений)")
    p_list.add_argument("--category", choices=sorted(VALID_CATEGORIES), default=None)
    p_list.add_argument("--station", default=None)
    p_list.add_argument("--query", default=None)

    p_get = sub.add_parser("get", help="Запросить значение токена через GUI-подтверждение")
    p_get.add_argument("name", help="Имя ключа")
    p_get.add_argument("--reason", default="Запрос из CLI", help="Причина доступа")

    p_set = sub.add_parser("set", help="Записать/обновить токен через GUI-подтверждение")
    p_set.add_argument("name", help="Имя ключа")
    p_set.add_argument(
        "value",
        nargs="?",
        default=None,
        help="Значение токена (лучше передавать через --value-stdin или интерактивный ввод)",
    )
    p_set.add_argument(
        "--value-stdin",
        action="store_true",
        help="Прочитать значение секрета из stdin (не попадает в историю команд и argv)",
    )
    p_set.add_argument("--category", choices=sorted(VALID_CATEGORIES), default="other")
    p_set.add_argument("--station", default="")
    p_set.add_argument("--description", default="")
    p_set.add_argument("--reason", default="Запись из CLI")

    p_del = sub.add_parser("delete", help="Удалить токен через GUI-подтверждение")
    p_del.add_argument("name", help="Имя ключа")
    p_del.add_argument("--reason", default="Удаление из CLI")

    args = parser.parse_args(argv)
    cmd = args.cmd or "gui"

    if cmd == "gui":
        from tools.token_vault.gui import launch_gui

        launch_gui(vault_dir=args.vault_dir)
        return 0

    if cmd == "mcp":
        run_mcp_server(vault_dir=args.vault_dir)
        return 0

    client = VaultBridgeClient(vault_dir=args.vault_dir)
    try:
        if cmd == "status":
            print(json.dumps(client.status(), ensure_ascii=False, indent=2))
        elif cmd == "list":
            items = client.list_secrets(
                category=args.category,
                station=args.station,
                query=args.query,
                actor="cli",
            )
            print(json.dumps(items, ensure_ascii=False, indent=2))
        elif cmd == "get":
            res = client.get_secret(name=args.name, reason=args.reason, actor="cli")
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif cmd == "set":
            if args.value_stdin and args.value is not None:
                print("Ошибка: не передавайте одновременно позиционный value и --value-stdin", file=sys.stderr)
                return 1
            if args.value_stdin:
                secret_value = sys.stdin.read().rstrip("\r\n")
            elif args.value is not None:
                print(
                    "Предупреждение: передача секрета позиционным аргументом видна в списке процессов и истории. "
                    "Используйте --value-stdin или интерактивный ввод.",
                    file=sys.stderr,
                )
                secret_value = args.value
            else:
                try:
                    secret_value = getpass.getpass("Значение секрета: ")
                except (EOFError, KeyboardInterrupt):
                    print("Ошибка: ввод секрета отменён", file=sys.stderr)
                    return 1
            if not secret_value:
                print("Ошибка: значение секрета не может быть пустым", file=sys.stderr)
                return 1
            res = client.set_secret(
                name=args.name,
                value=secret_value,
                category=args.category,
                station=args.station,
                description=args.description,
                reason=args.reason,
                actor="cli",
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif cmd == "delete":
            res = client.delete_secret(name=args.name, reason=args.reason, actor="cli")
            print(json.dumps(res, ensure_ascii=False, indent=2))
    except VaultBridgeError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
