---
name: token-vault
description: >-
  How to safely read and write LPG project secrets (Shelly device tokens,
  station-edge tokens, central server secrets) via the local LPG Token Vault
  GUI and MCP server with explicit user approval.
---

# LPG Token Vault Workflow

Локальное хранилище токенов (`tools/token_vault/`) хранит зашифрованные секреты в `%LOCALAPPDATA%\lpg-token-vault\vault.db` (вне git) и выдаёт их ИИ только с явного подтверждения пользователя в запущенном GUI-окне.

## Инструменты MCP (`lpg-token-vault`)

1. `vault_status` — проверить, запущено ли окно `LPG Token Vault` и разблокирован ли сейф.
2. `vault_list` — получить список имён и метаданных (категория, АГЗС, описание) **без раскрытия значений**.
3. `vault_get(name, reason)` — запросить значение токена. Всегда указывайте чёткую причину `reason`: она отображается во всплывающем окне у пользователя.
4. `vault_set(name, value, category, reason, station?, description?, tags?)` — создать или обновить токен (требует подтверждения в GUI).
5. `vault_delete(name, reason)` — удалить токен (требует подтверждения в GUI).

## Соглашение об именовании ключей

- Центральный сервер (`central_server`): `server/auth_secret`, `server/admin_password`, `server/postgres_password`, `server/ingest_token`, `server/gps_ingest_token`, `server/edge_release_private_key`, `server/edge_release_public_key`.
- Датчики Shelly (`shelly`): `shelly/<station_slug>/<tank_id>` (например, `shelly/agzs-01/tank-1`).
- Станционный узел (`station_edge`): `station/<station_slug>/edge_token`.
- VPS / SSH (`vps_ssh`): `vps/<key_name>`.

## Правила безопасности для ИИ

- Никогда не записывайте полученные значения токенов в файлы репозитория, логи или коммиты.
- Перед чтением неизвестного ключа сначала вызовите `vault_list`, чтобы узнать точное имя.
- Если `vault_status` сообщает, что GUI не запущено или заблокировано — попросите пользователя запустить `python -m tools.token_vault` (или `tools/token_vault/run_vault.pyw`) и разблокировать сейф.
