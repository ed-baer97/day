---
name: project-rag
description: >-
  How to use the local LPG Project RAG MCP tools and CLI to orient quickly in the
  codebase, trace symbol dependencies, inspect architectural decisions (docs/adr/),
  and keep project knowledge up to date.
---

# LPG Project RAG Workflow

Use the `lpg-project-rag` MCP tools (`rag_map`, `rag_search`, `rag_symbol`, `rag_related`, `rag_status`, `rag_reindex`) before manually scanning directories or reading large files.

## Tool Selection Guide

1. **High-level orientation (`rag_map`)**:
   - Call `rag_map` (optionally with `subsystem`: `backend`, `frontend`, `station-edge`, `deploy`, `hardware`, `adr`, `docs`, `tools`) to inspect subsystem sizes, core modules by fan-in, FastAPI endpoints, CLI commands, and ADRs.
2. **Conceptual or cross-language search (`rag_search`)**:
   - Accepts Russian and English queries (`intfloat/multilingual-e5-large`, 512-token window, + SQLite FTS5 BM25).
   - Filter with `subsystem` when targeting a specific area.
   - Use `code_only=true` to search only source code, `docs_only=true` for Markdown/Word specs, `kinds=[...]` for specific chunk kinds, and `max_per_file` (default `2`) to prevent one long document from flooding `top_k`.
   - Test files are excluded by default unless `include_tests=true` or the query asks for tests/pytest.
3. **Exact symbol & callers/imports (`rag_symbol`)**:
   - Pass a class, function, FastAPI route path, or CLI command name to get file path, line range, signature, `imports_files`, and `imported_by`.
4. **Impact & context around a file (`rag_related`)**:
   - Pass a workspace-relative POSIX path (e.g. `backend/app/domain/tank_book.py`) to inspect direct imports, reverse importers, defined symbols, and semantically related docs/ADRs.
5. **Index health & manual rebuild (`rag_status`, `rag_reindex`)**:
   - MCP queries refresh changed files as text (chunks, FTS, import graph) and do not run the embedding model.
   - Vectors are computed by `rag_reindex`, `python tools/project_rag/cli.py index`, and the git hooks (`post-commit`, `post-merge`, `post-checkout`).
   - A long-lived MCP process reloads its vector cache when `last_indexed_at` in the index changes.
   - A `PROJECT_RAG_MODEL` switch is not migrated by search. Call `rag_reindex` (or CLI `index`) to rebuild vectors. Until then semantic search stays on BM25.
   - `rag_status` reports stale files and model mismatch without loading the ONNX model.

## CLI Fallback (if MCP tools are not active)

```powershell
python tools/project_rag/cli.py map
python tools/project_rag/cli.py search "ваш вопрос по проекту"
python tools/project_rag/cli.py symbol TankBookState
python tools/project_rag/cli.py related station-edge/agzs_edge/sync.py
python tools/project_rag/cli.py status
```

## Recording Long-Term Architectural Knowledge (`docs/adr/`)

When making durable architectural changes (new API contracts, database migrations, protocol changes, safety policies):
- Add a numbered Markdown ADR in `docs/adr/NNNN-short-slug.md` using the template in `docs/adr/README.md`.
- The next MCP query indexes the new ADR into FTS immediately. Its embedding appears after `rag_reindex`, CLI `index`, or the git hook.
