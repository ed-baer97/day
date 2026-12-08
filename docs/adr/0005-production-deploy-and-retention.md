# 0005. Площадка: реальный IP, пул Postgres, outbox и тайлы карты

- **Дата:** 2026-12-08
- **Статус:** Принято
- **Затрагиваемые модули:** `deploy/`, `backend/app/database.py`, `backend/app/main.py`, `backend/alembic/versions/0016_truck_trips_and_tank_cascade.py`, `station-edge/agzs_edge/service.py`, `frontend/src/components/MapView.tsx`

## Контекст

Docker публикует порты мимо ufw. При userland-proxy nginx видит шлюз моста, а не клиента, и `limit_req` вместе с блокировкой входа считают всех одним адресом. Доверять весь диапазон `172.16.0.0/12`, пока порт 80 открыт наружу, нельзя: клиент подставит свой `X-Forwarded-For`.

На VPS опрос Shelly бесполезен (датчик в LAN станции). Выборки партий и пул соединений не имели потолка. Таблица `truck_trips` жила только в ORM, а `tanks.station_id` в миграции `0001` не совпадал с `ON DELETE CASCADE` модели. Очередь станции после `401/403` ждала рестарта процесса, отправленные строки outbox не чистились.

## Решение

1. Сервис `web` слушает `127.0.0.1:8080:80`. Сеть compose `lpg` фиксирована: `172.28.10.0/24`, шлюз `172.28.10.1`. Nginx доверяет только `127.0.0.1` и этот шлюз и перезаписывает `X-Forwarded-For` на `$remote_addr`. Профиль `caddy` запускает Caddy в `network_mode: host`: Let's Encrypt и `reverse_proxy` на `127.0.0.1:8080`.
2. Сервис `db-backup` раз в сутки пишет сжатый `pg_dump -Fc` в `deploy/backups` и удаляет копии старше `BACKUP_RETENTION_DAYS` (по умолчанию 14). Это копия на том же диске; вынос за пределы VPS остаётся задачей оператора.
3. `deploy/publish_edge_release.py` копирует `.whl` в том `lpg_releases`, подписывает манифест Ed25519 и делает `PUT /api/v1/ingest/edge/release`.
4. Движок приложения: `pool_size` 5, `max_overflow` 10, `pool_recycle` 1800 с, `statement_timeout` 30 с только на соединении API. `SHELLY_POLLER_ENABLED` на площадке `false`. `GET /batches` принимает `limit` от 1 до 500 (по умолчанию 200).
5. Миграция `0016` создаёт `truck_trips` по модели и пересоздаёт внешний ключ `tanks.station_id` с `ON DELETE CASCADE`.
6. Поток синхронизации станции раз в 10 минут возвращает `auth_blocked` в `pending` и удаляет `outbox_queue` со статусом `sent` старше 30 дней. Таблица `dispenses` не чистится.
7. Тайлы карты читаются из `VITE_MAP_TILE_URL` на сборке образа `web`. Пустое значение оставляет OSM HOT. CI гоняет ruff, четыре набора pytest, `tsc` и сборку фронтенда.

## Последствия и инварианты

- Адрес `set_real_ip_from` и `gateway` сети `lpg` меняются только вместе. Не публиковать `web` на `0.0.0.0`.
- Caddy с проброшенными `80:443` из моста Docker снова прячет всех клиентов за шлюзом и обходит ufw. Профиль остаётся на сети хоста.
- `statement_timeout` не ставится роли PostgreSQL: миграции и `pg_dump` его не наследуют.
- Потолок партий — 500 и в памяти, и в Postgres. Кабинет запрашивает 500 и помечает усечённый реестр.
- Возврат `auth_blocked` не сбрасывает счётчик попыток и не выполняется на каждом интервале синка (5 с).
