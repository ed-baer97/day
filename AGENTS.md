# Цифровой след LPG — Руководство для ИИ-агентов

Сквозной контроль СУГ: **Завод → Партия → Газовоз → АГЗС → Резервуар → ТРК → Продажа**.
Приоритет системы: сбор телеметрии, цифровой след партии, физический/книжный баланс и детекция расхождений (не удалённое управление колонками).

## Как ориентироваться по проекту (RAG-first)

Перед ручным поиском по файлам используй инструменты **Project RAG**. В Cursor сервер подключён через `.cursor/mcp.json`, в Antigravity — плагином `.agents/plugins/lpg-project-rag/`. Имя сервера в обоих случаях `lpg-project-rag`.
1. `rag_map` — обзор подсистем, ядерных модулей (fan-in), FastAPI-эндпоинтов, CLI-команд и ADR.
2. `rag_search` — гибридный семантический + BM25 поиск по коду, `.md`, `.docx` и `docs/adr/` (работают запросы на русском и английском).
3. `rag_symbol` — поиск точного определения класса/функции/маршрута и его графа импортов.
4. `rag_related` — входящие/исходящие импорты файла и семантически близкие модули и ADR.

Запросы MCP обновляют текст, символы и граф импортов и не считают эмбеддинги, чтобы ответ не ждал модель. Векторы строят `rag_reindex`, `python tools/project_rag/cli.py index` и git-хуки после `install-hooks`. Кеш векторов в процессе MCP сбрасывается по полю `last_indexed_at`. Смена модели не происходит сама: её переносит только явная переиндексация. Пока она не сделана, поиск остаётся на BM25.

CLI-запасной вариант (если MCP недоступен):
```powershell
python tools/project_rag/cli.py map
python tools/project_rag/cli.py search "<запрос>"
python tools/project_rag/cli.py symbol <ИмяСимвола>
python tools/project_rag/cli.py related <относительный/путь>
```

## Карта подсистем

| Каталог | Назначение |
|---|---|
| `backend/` | FastAPI (`/api/v1`), доменный баланс, адаптеры хранения `memory` и `postgres`, миграции Alembic |
| `frontend/` | React 18 + TypeScript + Vite + MapLibre GL (витрина наличия, карта, кабинеты) |
| `station-edge/` | Автономный узел станции (`agzs_edge`): АСКА-02 + УЗГС-01 (Искра 1.72), SQLite WAL, outbox sync, `monitor --kiosk`, auto-updater |
| `deploy/` | Production Docker Compose (`nginx`, `api`, `postgres`) и шаблоны `.env` |
| `hardware/` | Корпуса и правила/сервисы для оборудования станции (Shelly Plus Uni, udev/systemd) |
| `docs/adr/` | Журнал архитектурных решений (Architecture Decision Records) |
| `tools/project_rag/` | Локальная гибридная RAG-система (FTS5 + `intfloat/multilingual-e5-large` + AST-граф + MCP для Cursor и Antigravity) |
| `tools/token_vault/` | Локальный сейф секретов вне git: AES-256-GCM, мастер-пароль scrypt, опциональный Windows DPAPI, подтверждение в GUI перед выдачей значения ИИ |

## Обязательные архитектурные инварианты

1. **Чистый домен (`backend/app/domain/*`):** не импортирует `fastapi`, `sqlalchemy`, `app.schemas`, `app.services`, `app.models`, `app.routers`, `app.config` (проверяется AST-тестами в `backend/tests/test_architecture_and_parity.py`).
2. **Изоляция сервисов (`backend/app/services/*`):** не импортирует `fastapi`.
3. **Изоляция PostgreSQL-адаптера:** `backend/app/services/postgres_account.py` не импортирует memory-адаптеры (`catalog`, `device_ingest`, `batch_book`, `station_accounts`, `shift_book`, `memory_account`, `shelly_link`).
4. **Границы роутеров (`backend/app/routers/*`):** роутеры не импортируют другие роутеры (кроме `app.routers.deps`).
5. **Безопасность `station-edge`:** опрос колонки ведётся командой чтения («Тест», `0x34` протокола Искра 1.72) без команд пуска (`0x35`) и задания дозы (`0x39`), а строгий режим без авто-останова/сброса (`0x36`/`0x37`/`0x38`) включается `AGZS_READ_ONLY=1` (см. ADR 0002); отправка отпусков идемпотентна по `external_txn_id`; обновления с VPS проверяются подписью (`Ed25519` / `HMAC-SHA256`) и `SHA-256` и применяются только в простое.
6. **Секреты проекта:** не читать `%LOCALAPPDATA%\lpg-token-vault\vault.db` и `bridge.json` и не вызывать DPAPI. Значение секрета запрашивать только через MCP `lpg-token-vault` (`vault_get` с причиной); запись и удаление каждый раз ждут кнопку в GUI. DPAPI при создании сейфа выключен. Мастер-пароль — не короче 12 символов. Подробности: `tools/token_vault/README.md`, ADR 0004.

## Проверки и тесты

```powershell
pytest -c backend/pytest.ini backend/tests -q
pytest -c station-edge/pyproject.toml station-edge/tests -q
pytest -c tools/project_rag/tests/pytest.ini tools/project_rag/tests -q
pytest -c tools/token_vault/tests/pytest.ini tools/token_vault/tests -q
ruff check backend station-edge tools/project_rag tools/token_vault
```

Для `frontend/`:
```powershell
cd frontend && npx tsc --noEmit && npm run build
```

## Развитие базы знаний

При принятии или изменении важного архитектурного решения, протокола, модели данных или контракта API — создавай или обновляй запись в `docs/adr/NNNN-<slug>.md` (см. `docs/adr/README.md`). Следующий запрос MCP сразу кладёт ADR в текстовый индекс. Эмбеддинг этой записи появляется после `rag_reindex`, `cli.py index` или git-хука.
