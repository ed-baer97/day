# LPG Project RAG (`tools/project_rag`)

Локальная гибридная RAG-система для проекта **«Цифровой след LPG»**, позволяющая ИИ-ассистенту за секунды находить код, архитектурные решения, схемы, API-эндпоинты и связи между модулями без ручного перебора файлов.

## Как это устроено

- **Лексический поиск:** SQLite FTS5 (`BM25`) с разбиением `camelCase` и `snake_case` идентификаторов, фильтрацией стоп-слов и префиксным стеммингом русских словоформ.
- **Семантический поиск:** локальная мультиязычная ONNX-модель `intfloat/multilingual-e5-large` (окно 512 токенов, префиксы `query:` / `passage:`) через `fastembed` с ленивой загрузкой (лёгкие команды `status`/`map`/`symbol` не грузят модель в память) и автоматическим fallback на `HashNgramProvider` в `auto`-режиме при отсутствии кеша модели. Через `PROJECT_RAG_MODEL` можно вернуться к `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (128 токенов) или `sentence-transformers/paraphrase-multilingual-mpnet-base-v2`.
- **AST и граф зависимостей:** точное извлечение Python-классов (включая декораторы)/функций/FastAPI-роутов (с учётом префиксов `include_router(..., prefix=...)` из `main.py`)/CLI-команд, TypeScript/React-компонентов и страниц, Markdown-секций и разделов `.docx`, а также двусторонних `import` / `imported_by` связей с дедуплицированным `fan-in`.
- **Инкрементальность:** индекс лежит в `.rag/index.db` (в `.gitignore`). Проверка идёт по `mtime`, размеру и SHA-256.
  - Запрос **CLI** (`search`, `map`, `symbol`, `related`) доиндексирует изменившиеся файлы вместе с векторами.
  - Запрос **MCP** (`rag_search`, `rag_map`, `rag_symbol`, `rag_related`) обновляет чанки, FTS и граф импортов и не вызывает модель, чтобы ответ не ждал `e5-large`. Векторы считает `index`, `rag_reindex` и git-хуки.
  - Долгоживущий процесс MCP держит матрицу векторов в памяти и сбрасывает её, когда в базе меняется `last_indexed_at`. Индексация из другого процесса подхватывается следующим запросом.
  - Смена `PROJECT_RAG_MODEL` не пересчитывается поиском. Индекс на новую модель переносит только явный `index` / `rag_reindex`.

## Быстрые команды CLI

```powershell
# Установка зависимостей
pip install -r tools/project_rag/requirements.txt

# Первичная индексация (или принудительная пересборка)
python tools/project_rag/cli.py index
python tools/project_rag/cli.py index --force

# Проверка состояния индекса
python tools/project_rag/cli.py status

# Живая карта проекта (подсистемы, ядро, эндпоинты, CLI, ADR)
python tools/project_rag/cli.py map

# Поиск на русском или английском (с фильтрацией по коду/докам и ограничением чанков на файл)
python tools/project_rag/cli.py search "как рассчитывается расхождение баланса резервуара"
python tools/project_rag/cli.py search "как рассчитывается расхождение баланса резервуара" --code-only
python tools/project_rag/cli.py search "протокол Искра 1.72" --docs-only --max-per-file 1

# Поиск символа и графа импортов (текстовый вывод или --json)
python tools/project_rag/cli.py symbol OutboxSyncWorker
python tools/project_rag/cli.py related backend/app/domain/tank_book.py

# Установка git-хуков фонового автообновления индекса после commit / merge / checkout
python tools/project_rag/cli.py install-hooks
```

Хуки `post-commit`, `post-merge` и `post-checkout` запускают `cli.py index --skip-if-locked` (в том числе из git worktree). Они считают векторы. Если хук не стоит, после правок вызовите `index` или `rag_reindex`: иначе MCP видит свежий текст, а семантический ранг остаётся от прошлого полного индекса.

## Подключение как MCP-сервер

Один и тот же stdio-сервер `tools/project_rag/mcp_server.py` подключён в обоих редакторах. Оба конфига ищут скрипт от корня репозитория и фиксируют `PROJECT_RAG_MODEL=intfloat/multilingual-e5-large`, поэтому Cursor и Antigravity читают один индекс `.rag/index.db`.

| Редактор | Конфиг |
|---|---|
| Cursor | `.cursor/mcp.json` (после правки конфига включите сервер `lpg-project-rag` в настройках MCP или перезапустите Cursor) |
| Antigravity | `.agents/plugins/lpg-project-rag/` (плагин проекта, `disabled: false`; после смены модели перезапустите MCP-процесс) |

Инструменты:
- `rag_map` — карта архитектуры;
- `rag_search` — гибридный поиск по коду и документам;
- `rag_symbol` — поиск определений и связей;
- `rag_related` — зависимости и похожие файлы/документы;
- `rag_status` — проверка состояния индекса;
- `rag_reindex` — принудительная переиндексация.

## Переменные окружения

- `PROJECT_RAG_ROOT` — переопределить корень репозитория.
- `PROJECT_RAG_DB` — путь к SQLite-базе индекса (по умолчанию `<root>/.rag/index.db`).
- `PROJECT_RAG_EMBEDDER` — `auto` (по умолчанию), `fastembed` или `hash` (облегчённый режим без модели).
- `PROJECT_RAG_MODEL` — модель `fastembed` (по умолчанию `intfloat/multilingual-e5-large`). Смена модели не пересчитывается поисковым запросом: индекс переносится явным `index` / `rag_reindex`. Запросы MCP при грязных файлах обновляют текстовый индекс и не вызывают эмбеддер; векторы считает `index` и git-хук. Первый запуск скачивает ONNX-веса (~2.2 ГБ) в `.rag/models`.
- `PROJECT_RAG_CACHE_DIR` — каталог кеша моделей ONNX.
