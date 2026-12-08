# 0001. Слоистая архитектура Backend, паритет Memory/Postgres и модель баланса

- **Дата:** 2026-12-03
- **Статус:** Принято
- **Затрагиваемые модули:** `backend/app/domain/*`, `backend/app/services/*`, `backend/app/routers/*`, `backend/tests/test_architecture_and_parity.py`

## Контекст

Платформа «Цифровой след LPG» должна работать в двух режимах хранения:
- `ACCOUNT_STORE=memory` — быстрый локальный стенд и автотесты без внешней БД (с опциональным JSON-снимком `STATE_PATH`);
- `ACCOUNT_STORE=postgres` — промышленная площадка (PostgreSQL 16 + PostGIS, несколько воркеров, строковые блокировки).

При этом математика расчёта остатков резервуара, калибровки датчика Холла и классификации расхождений не должна расходиться между стендом и продом, а также не должна зависеть от FastAPI или SQLAlchemy.

## Решение

1. **Строгое разделение слоёв:**
   - `backend/app/domain/` — чистая доменная логика (`tank_book.py`, `balance.py`, `calibration.py`, `entities.py`, `errors.py`, `policy.py`, `access.py`, `shifts.py`, `trail.py`, `edge_release.py`). Не импортирует `fastapi`, `sqlalchemy`, `pydantic`, `app.schemas`, `app.services`, `app.models`, `app.routers`, `app.config`, `app.database`.
   - `backend/app/services/account.py` — единый порт учёта и сервисная оркестрация над адаптерами `memory_account.py` и `postgres_account.py` (`services/pg/{catalog,ingest,balance,batches,shifts,users,edge_fleet,snapshot}.py`), включая реестр OTA-релизов `edge_fleet`. Сервисный слой не импортирует `fastapi`, `starlette` и `app.routers`.
   - Memory-адаптеры (`catalog`, `device_ingest`, `batch_book`, `balance_log`, `station_accounts`, `shift_book`, `edge_fleet_memory`, `memory_account`, `shelly_link`) не импортируют `sqlalchemy`, `app.models` и `app.database` (движок SQLAlchemy в `database.py` создаётся лениво только при обращении к БД).
   - `postgres_account.py` и `services/pg/*` полностью изолированы от модулей memory-хранилища.
   - Роутеры `backend/app/routers/*` не импортируют другие роутеры напрямую (кроме `app.routers.deps`).
2. **Единые доменные ошибки:** бизнес-исключения наследуются от `DomainError` (`NotFoundError`, `ValidationError`, `ConflictError`, `ForbiddenError`, `CalibrationRequired`) и централизованно транслируются в HTTP-ответы в `app/main.py`.
3. **Принцип баланса резервуара (`domain/balance.py`, `domain/tank_book.py`):**
   - Книжный остаток ведёт колонка: `calculated_remainder = opening_liters + receipts_liters - (dispense_liters - dispense_before_receipts)` после первой приёмки.
   - Датчик уровня (Shelly Plus Uni) выступает ориентиром с допуском (`sensor_band_liters`: `max(100 л, 2% ёмкости)`), а порог ухода без колонки (`unmetered_drop_liters`) составляет `max(300 л, 3% ёмкости)`.

## Последствия и инварианты

- Нарушение границ импортов и расхождение поведения `memory` vs `postgres` автоматически ловится тестами в `backend/tests/test_architecture_and_parity.py`.
- Новая бизнес-логика должна добавляться сначала в `app/domain/`, затем подключаться в обоих адаптерах через `app/services/account.py`.
