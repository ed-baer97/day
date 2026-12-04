# Цифровой след LPG — Руководство для ИИ-агентов

Сквозной контроль СУГ: **Завод → Партия → Газовоз → АГЗС → Резервуар → ТРК → Продажа**.
Приоритет системы: сбор телеметрии, цифровой след партии, физический/книжный баланс и детекция расхождений (не удалённое управление колонками).

## Как ориентироваться по проекту (RAG-first)

Перед ручным поиском по файлам используй инструменты **Project RAG**. В Cursor сервер подключён через `.cursor/mcp.json`, в Antigravity — плагином `.agents/plugins/lpg-project-rag/`. Имя сервера в обоих случаях `lpg-project-rag`.
1. `rag_map` — обзор подсистем, ядерных модулей (fan-in), FastAPI-эндпоинтов, CLI-команд и ADR.
2. `rag_search` — гибридный семантический + BM25 поиск по коду, `.md`, `.docx` и `docs/adr/` (работают запросы на русском и английском).
3. `rag_symbol` — поиск точного определения класса/функции/маршрута и его графа импортов.
4. `rag_related` — входящие/исходящие импорты файла и семантически близкие модули и ADR.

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

## Обязательные архитектурные инварианты

1. **Чистый домен (`backend/app/domain/*`):** не импортирует `fastapi`, `sqlalchemy`, `app.schemas`, `app.services`, `app.models`, `app.routers`, `app.config` (проверяется AST-тестами в `backend/tests/test_architecture_and_parity.py`).
2. **Изоляция сервисов (`backend/app/services/*`):** не импортирует `fastapi`.
3. **Изоляция PostgreSQL-адаптера:** `backend/app/services/postgres_account.py` не импортирует memory-адаптеры (`catalog`, `device_ingest`, `batch_book`, `station_accounts`, `shift_book`, `memory_account`, `shelly_link`).
4. **Границы роутеров (`backend/app/routers/*`):** роутеры не импортируют другие роутеры (кроме `app.routers.deps`).
5. **Безопасность `station-edge`:** опрос колонки по умолчанию только чтением (команда «Тест» протокола Искра 1.72); отправка отпусков идемпотентна по `external_txn_id`; обновления с VPS проверяются подписью (`Ed25519` / `HMAC-SHA256`) и `SHA-256` и применяются только в простое.

## Проверки и тесты

```powershell
pytest -c backend/pytest.ini backend/tests -q
pytest -c station-edge/pyproject.toml station-edge/tests -q
pytest -c tools/project_rag/tests/pytest.ini tools/project_rag/tests -q
ruff check backend station-edge tools/project_rag
```

Для `frontend/`:
```powershell
cd frontend && npx tsc --noEmit && npm run build
```

## Развитие базы знаний

При принятии или изменении важного архитектурного решения, протокола, модели данных или контракта API — создавай или обновляй запись в `docs/adr/NNNN-<slug>.md` (см. `docs/adr/README.md`). RAG подхватит её автоматически при следующем запросе.
