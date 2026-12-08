"""Tests for LPG Project RAG chunkers, incremental indexer, hybrid search, graph, and MCP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import docx  # type: ignore[import-untyped]
import pytest

from tools.project_rag.chunkers import ChunkRecord, chunk_file, normalize_search_text
from tools.project_rag.cli import _install_git_hooks
from tools.project_rag.config import RagConfig
from tools.project_rag.engine import RagEngine
from tools.project_rag.store import FileMeta


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture()
def mini_repo(tmp_path: Path) -> Path:
    """Create a realistic multi-subsystem sample repository for testing."""
    _write(
        tmp_path / "backend" / "app" / "domain" / "balance.py",
        '''"""Pure domain tank balance calculations."""

def sensor_band_liters(capacity_liters: float) -> float:
    """Return allowed sensor deviation band."""
    return max(100.0, capacity_liters * 0.02)

class TankBalanceEngine:
    """Computes book remainder and shortage delta."""

    def compute_delta(self, calculated: float, actual: float) -> float:
        return round(actual - calculated, 2)
''',
    )
    _write(
        tmp_path / "backend" / "app" / "routers" / "ingest.py",
        '''"""Ingest HTTP endpoints."""

from fastapi import APIRouter
from app.domain.balance import TankBalanceEngine, sensor_band_liters

router = APIRouter()

@router.post("/api/v1/ingest/dispense")
def ingest_dispense(volume_ml: int) -> dict:
    """Receive pump dispense event."""
    return {"ok": True, "volume_ml": volume_ml}
''',
    )
    _write(
        tmp_path / "backend" / "tests" / "test_balance_sample.py",
        '''"""Unit tests for balance."""

def test_sensor_band():
    assert True
''',
    )
    _write(
        tmp_path / "station-edge" / "agzs_edge" / "sync.py",
        '''"""Outbox sync worker."""

class OutboxSyncWorker:
    """Uploads buffered dispense events in batches."""

    def flush_once(self) -> int:
        return 0
''',
    )
    _write(
        tmp_path / "station-edge" / "agzs_edge" / "main.py",
        '''"""Edge CLI entrypoint."""

import argparse
from agzs_edge.sync import OutboxSyncWorker

def build_cli():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("serve")
    sub.add_parser("monitor")
    return p
''',
    )
    _write(
        tmp_path / "frontend" / "src" / "api" / "client.ts",
        """export interface StationInfo {
  id: string;
  name: string;
}

export function fetchStations(): Promise<StationInfo[]> {
  return Promise.resolve([]);
}
""",
    )
    _write(
        tmp_path / "frontend" / "src" / "pages" / "MapScreen.tsx",
        """import { fetchStations, StationInfo } from "../api/client";

export function MapScreen() {
  const items: StationInfo[] = [];
  void fetchStations;
  return items.length;
}
""",
    )
    _write(
        tmp_path / "docs" / "adr" / "0001-balance.md",
        """# 0001. Баланс резервуара

## Контекст
Сверка остатка резервуара и отпусков колонки.

```python
# comment inside fenced block should not split heading
def dummy():
    pass
```

## Решение
Используется полоса датчика `sensor_band_liters` и книжный остаток.
""",
    )
    _write(
        tmp_path / "backend" / "app" / "broken_syntax.py",
        "def broken(:\n    pass\n",
    )

    doc = docx.Document()
    doc.add_heading("Паспорт пилота", level=1)
    doc.add_paragraph("Станция оснащается адаптером АСКА-02 и датчиком Shelly Plus Uni.")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Узел"
    tbl.cell(0, 1).text = "Протокол"
    tbl.cell(1, 0).text = "УЗГС-01"
    tbl.cell(1, 1).text = "Искра 1.72"
    doc.save(str(tmp_path / "Паспорт.docx"))

    # Ignored directory must never be indexed
    _write(tmp_path / "frontend" / "node_modules" / "pkg" / "index.js", "export const x = 1;")
    return tmp_path


def test_chunkers_ast_ts_md_docx_and_fallback(mini_repo: Path) -> None:
    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")

    py_chunks, py_syms, py_edges = chunk_file(
        mini_repo, "backend/app/routers/ingest.py", cfg
    )
    assert any(s.kind == "endpoint" and s.name == "POST /api/v1/ingest/dispense" for s in py_syms)
    assert any(e.dst_module == "app.domain.balance" for e in py_edges)
    assert any("ingest_dispense" in c.symbol_name for c in py_chunks)

    ts_chunks, ts_syms, ts_edges = chunk_file(
        mini_repo, "frontend/src/pages/MapScreen.tsx", cfg
    )
    assert any(s.name == "MapScreen" and s.kind == "component" for s in ts_syms)
    assert any(e.dst_module == "../api/client" for e in ts_edges)
    assert ts_chunks

    md_chunks, md_syms, _ = chunk_file(mini_repo, "docs/adr/0001-balance.md", cfg)
    heading_names = {s.name for s in md_syms}
    assert "Контекст" in heading_names
    assert "Решение" in heading_names
    assert "comment inside fenced block should not split heading" not in heading_names
    assert any("dummy()" in c.content for c in md_chunks)

    docx_chunks, docx_syms, _ = chunk_file(mini_repo, "Паспорт.docx", cfg)
    assert docx_chunks
    assert any("АСКА-02" in c.content for c in docx_chunks)
    assert any("Искра 1.72" in c.content for c in docx_chunks)
    assert any(s.name == "Паспорт пилота" for s in docx_syms)

    broken_chunks, _, _ = chunk_file(mini_repo, "backend/app/broken_syntax.py", cfg)
    assert broken_chunks and broken_chunks[0].kind == "python_fallback"

    norm = normalize_search_text("OutboxSyncWorker dispensed_ml")
    assert "outbox sync worker" in norm
    assert "dispensed ml" in norm


def test_incremental_index_update_and_delete(mini_repo: Path) -> None:
    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)

    first = engine.index()
    assert first["indexed"] >= 9
    assert first["deleted"] == 0
    assert "frontend/node_modules/pkg/index.js" not in engine.store.get_files_map()

    second = engine.index()
    assert second["indexed"] == 0
    assert second["skipped"] == first["total_files"]

    # Modify one file (ensure mtime advances reliably across filesystems)
    target = mini_repo / "station-edge" / "agzs_edge" / "sync.py"
    time.sleep(0.02)
    target.write_text(
        target.read_text(encoding="utf-8") + "\n# updated marker\n",
        encoding="utf-8",
    )
    os.utime(target, (time.time() + 2, time.time() + 2))

    third = engine.index()
    assert third["indexed"] == 1
    assert third["skipped"] == first["total_files"] - 1

    # Delete a file and ensure auto-refresh removes it
    (mini_repo / "backend" / "app" / "broken_syntax.py").unlink()
    status_before = engine.status()
    assert status_before["stale_deleted_files"] == 1

    engine.ensure_fresh()
    assert "backend/app/broken_syntax.py" not in engine.store.get_files_map()


def test_hybrid_search_symbol_graph_and_map(mini_repo: Path) -> None:
    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()

    # Production search excludes tests by default
    res = engine.search("sensor_band_liters")
    assert res["include_tests"] is False
    assert res["count"] > 0
    assert not any("test_balance_sample.py" in r["rel_path"] for r in res["results"])
    assert any("balance.py" in r["rel_path"] for r in res["results"])

    # Query mentioning tests enables test files
    res_tests = engine.search("test_sensor_band pytest")
    assert res_tests["include_tests"] is True
    assert any("test_balance_sample.py" in r["rel_path"] for r in res_tests["results"])

    # Punctuation / URL queries never crash SQLite FTS5
    res_url = engine.search("/api/v1/ingest/dispense (volume_ml) - 'ok' *")
    assert res_url["count"] > 0
    assert res_url["results"][0]["rel_path"] == "backend/app/routers/ingest.py"

    # Bidirectional import graph for Python and TS
    sym = engine.find_symbol("TankBalanceEngine")
    assert sym["count"] >= 1
    assert "backend/app/routers/ingest.py" in sym["symbols"][0]["imported_by"]

    rel_ts = engine.related_files("frontend/src/api/client.ts")
    assert "frontend/src/pages/MapScreen.tsx" in rel_ts["imported_by"]

    rmap = engine.repo_map()
    assert rmap["endpoints_count"] == 1
    assert any(c["command"] == "serve" for c in rmap["cli_commands"])
    assert "docs/adr/0001-balance.md" in rmap["adrs"]


def test_mcp_stdio_server_end_to_end(mini_repo: Path) -> None:
    server_script = Path(__file__).resolve().parents[1] / "mcp_server.py"
    env = os.environ.copy()
    env["PROJECT_RAG_ROOT"] = str(mini_repo)
    env["PROJECT_RAG_EMBEDDER"] = "hash"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.Popen(
        [sys.executable, str(server_script)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    def send(obj: dict) -> None:
        line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        proc.stdin.write(line)
        proc.stdin.flush()

    def recv() -> dict:
        raw = proc.stdout.readline()
        assert raw, f"MCP server closed stdout unexpectedly; stderr={proc.stderr.read().decode('utf-8', 'replace')}"
        return json.loads(raw.decode("utf-8"))

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
        init_resp = recv()
        assert init_resp["result"]["serverInfo"]["name"] == "lpg-project-rag"

        send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_resp = recv()
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        assert {"rag_search", "rag_symbol", "rag_map", "rag_related", "rag_status", "rag_reindex"} <= tool_names

        send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "rag_search", "arguments": {"query": "АСКА-02 Искра 1.72"}},
            }
        )
        search_resp = recv()
        assert search_resp["result"]["isError"] is False
        text_out = search_resp["result"]["content"][0]["text"]
        assert "Паспорт.docx" in text_out

        send({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rag_map", "arguments": {}}})
        map_resp = recv()
        assert map_resp["result"]["isError"] is False
        assert "POST /api/v1/ingest/dispense" in map_resp["result"]["content"][0]["text"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)


def test_router_prefixes_nested_health_and_mtime_drift(mini_repo: Path) -> None:
    _write(
        mini_repo / "backend" / "app" / "routers" / "stations.py",
        '''"""Stations router."""

from fastapi import APIRouter

router = APIRouter(prefix="/stations", tags=["stations"])

@router.get("")
def list_stations() -> list:
    return []

@router.post("/{station_id}/dispense")
def record_dispense(station_id: str) -> dict:
    return {"station_id": station_id}
''',
    )
    _write(
        mini_repo / "backend" / "app" / "main.py",
        '''"""App factory."""

from fastapi import FastAPI

def create_app() -> FastAPI:
    app = FastAPI()

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    return app
''',
    )

    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()

    rmap = engine.repo_map()
    endpoint_names = {ep["endpoint"] for ep in rmap["endpoints"]}
    assert "GET /stations" in endpoint_names
    assert "POST /stations/{station_id}/dispense" in endpoint_names
    assert "GET /health" in endpoint_names

    # Touch mtime without changing content: index() should persist new mtime and leave 0 stale files
    target = mini_repo / "backend" / "app" / "routers" / "stations.py"
    future = time.time() + 5
    os.utime(target, (future, future))
    assert engine.status()["stale_changed_files"] == 1

    res = engine.index()
    assert res["indexed"] == 0
    assert engine.status()["stale_changed_files"] == 0


def test_search_prefilter_code_docs_and_max_per_file(mini_repo: Path) -> None:
    _write(
        mini_repo / "hardware" / "sensor_guide.py",
        '''"""Hardware guide stub."""

def calibrate_shelly_voltage(volts: float) -> float:
    return volts
''',
    )
    _write(
        mini_repo / "docs" / "long_spec.md",
        "\n\n".join(
            f"## Раздел {i}\nПодробное описание баланса резервуара и калибровки датчика {i}."
            for i in range(1, 7)
        ),
    )

    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()

    # Pre-filtering by small subsystem works even when total chunks >> top_k
    hw_res = engine.search("calibrate shelly voltage", subsystem="hardware", top_k=3)
    assert hw_res["count"] >= 1
    assert all(r["rel_path"] == "hardware/sensor_guide.py" for r in hw_res["results"])

    # code_only excludes Markdown/docx, docs_only includes only docs
    code_res = engine.search("баланс резервуара sensor_band_liters", code_only=True, top_k=5)
    assert code_res["count"] > 0
    assert all(r["kind"] not in ("doc_section", "docx_section") for r in code_res["results"])

    docs_res = engine.search("баланс резервуара калибровка", docs_only=True, max_per_file=1, top_k=5)
    assert docs_res["count"] > 0
    assert all(r["kind"] in ("doc_section", "docx_section") for r in docs_res["results"])
    paths = [r["rel_path"] for r in docs_res["results"]]
    assert len(paths) == len(set(paths))


def test_store_batched_get_chunks_by_ids(tmp_path: Path) -> None:
    import numpy as np

    cfg = RagConfig(root_dir=tmp_path, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    chunks = [
        ChunkRecord(
            chunk_id=f"cid_{i:04d}",
            rel_path="backend/app/big.py",
            subsystem="backend",
            kind="function",
            symbol_name=f"fn_{i}",
            start_line=i + 1,
            end_line=i + 1,
            summary=f"fn_{i}",
            content=f"def fn_{i}(): pass",
            search_text=f"fn_{i}",
            is_test=False,
        )
        for i in range(1200)
    ]
    embeddings = np.zeros((1200, engine.embedder.dim), dtype=np.float32)
    engine.store.replace_file_data(
        file_meta=FileMeta(
            rel_path="backend/app/big.py",
            sha256="abc",
            mtime=1.0,
            size_bytes=100,
            subsystem="backend",
            language="python",
            is_test=False,
            indexed_at="2026-12-03T00:00:00+00:00",
        ),
        chunks=chunks,
        symbols=[],
        edges=[],
        embeddings=embeddings,
        model_id=engine.embedder.model_id,
    )
    fetched = engine.store.get_chunks_by_ids([c.chunk_id for c in chunks])
    assert len(fetched) == 1200


def test_install_git_hooks_and_portable_mcp_launcher(mini_repo: Path, tmp_path: Path) -> None:
    (mini_repo / ".git").mkdir(exist_ok=True)
    first = _install_git_hooks(mini_repo)
    assert len(first["installed"]) == 3
    post_commit = (mini_repo / ".git" / "hooks" / "post-commit").read_text(encoding="utf-8")
    assert "cli.py" in post_commit and "--skip-if-locked" in post_commit
    assert (mini_repo / ".git" / "hooks" / "post-checkout").is_file()
    second = _install_git_hooks(mini_repo)
    assert second["installed"] == []

    # Миграция устаревшего хука без конечного маркера сохраняет пользовательский префикс
    legacy_path = mini_repo / ".git" / "hooks" / "post-checkout"
    legacy_path.write_text(
        "#!/bin/sh\necho custom-hook\n# lpg-project-rag auto-index\n[ \"${3:-1}\" = \"0\" ] && exit 0\n",
        encoding="utf-8",
    )
    migrated = _install_git_hooks(mini_repo)
    assert [Path(p).name for p in migrated["installed"]] == ["post-checkout"]
    migrated_text = legacy_path.read_text(encoding="utf-8")
    assert "echo custom-hook" in migrated_text
    assert "exit 0" not in migrated_text
    assert "# /lpg-project-rag auto-index" in migrated_text
    assert _install_git_hooks(mini_repo)["installed"] == []

    # Worktree .git file with commondir
    wt_repo = tmp_path / "wt_repo"
    wt_repo.mkdir()
    common_git = tmp_path / "main_git"
    wt_git = common_git / "worktrees" / "wt1"
    wt_git.mkdir(parents=True)
    _write(wt_git / "commondir", "../..\n")
    _write(wt_repo / ".git", f"gitdir: {wt_git}\n")
    wt_res = _install_git_hooks(wt_repo)
    assert len(wt_res["installed"]) == 3
    assert (common_git / "hooks" / "post-commit").is_file()

    repo_root = Path(__file__).resolve().parents[3]
    config_paths = [
        repo_root / ".agents" / "plugins" / "lpg-project-rag" / "mcp_config.json",
        repo_root / ".cursor" / "mcp.json",
    ]
    for cfg_path in config_paths:
        mcp_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert mcp_cfg["mcpServers"]["lpg-project-rag"]["env"]["PROJECT_RAG_MODEL"] == (
            "intfloat/multilingual-e5-large"
        )

    server_cfg = json.loads(config_paths[0].read_text(encoding="utf-8"))["mcpServers"][
        "lpg-project-rag"
    ]
    cursor_cfg = json.loads(config_paths[1].read_text(encoding="utf-8"))["mcpServers"][
        "lpg-project-rag"
    ]
    assert server_cfg["cwd"] == "."
    assert cursor_cfg["args"] == server_cfg["args"]

    env = os.environ.copy()
    env.pop("PLUGIN_ROOT", None)
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    # Unexpanded IDE variable must be ignored safely while cwd="." resolves from plugin dir
    env["PROJECT_RAG_ROOT"] = "${workspaceFolder}"
    env["PROJECT_RAG_DB"] = str(mini_repo / ".rag" / "index.db")
    env["PROJECT_RAG_EMBEDDER"] = "hash"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    plugin_dir = repo_root / ".agents" / "plugins" / "lpg-project-rag"
    resolved_cwd = (plugin_dir / server_cfg["cwd"]).resolve()
    proc = subprocess.Popen(
        [sys.executable, *server_cfg["args"]],
        cwd=str(resolved_cwd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26"},
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        proc.stdin.flush()
        init_resp = json.loads(proc.stdout.readline().decode("utf-8"))
        assert init_resp["result"]["serverInfo"]["name"] == "lpg-project-rag"

        proc.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n").encode(
                "utf-8"
            )
        )
        proc.stdin.flush()
        tools_resp = json.loads(proc.stdout.readline().decode("utf-8"))
        assert "rag_search" in {t["name"] for t in tools_resp["result"]["tools"]}

        # NDJSON batch array [...] must not fall into Content-Length header parsing
        proc.stdin.write((json.dumps([{"jsonrpc": "2.0", "id": 3, "method": "ping"}]) + "\n").encode("utf-8"))
        proc.stdin.flush()
        batch_resp = json.loads(proc.stdout.readline().decode("utf-8"))
        assert batch_resp["error"]["code"] == -32600
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)


def test_include_router_prefixes_and_idempotency(mini_repo: Path) -> None:
    _write(
        mini_repo / "backend" / "app" / "config.py",
        '''class Settings:
    api_prefix: str = "/api/v1"

def get_settings() -> Settings:
    return Settings()
''',
    )
    _write(
        mini_repo / "backend" / "app" / "routers" / "tanks.py",
        '''from fastapi import APIRouter

router = APIRouter(prefix="/stations/{station_id}")

@router.get("/tanks")
def list_tanks(station_id: str) -> list:
    return []
''',
    )
    _write(
        mini_repo / "backend" / "app" / "routers" / "literal.py",
        '''from fastapi import APIRouter

router = APIRouter(prefix="/lit")

@router.post("/ping")
def ping_lit() -> dict:
    return {"ok": True}
''',
    )
    _write(
        mini_repo / "backend" / "app" / "main.py",
        '''from fastapi import FastAPI
from app.config import get_settings
from app.routers import tanks, literal

def create_app() -> FastAPI:
    app = FastAPI()
    settings = get_settings()
    prefix = settings.api_prefix
    app.include_router(tanks.router, prefix=prefix)
    app.include_router(literal.router, prefix="/api/v1")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    return app
''',
    )

    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()

    rmap = engine.repo_map()
    ep_names = {ep["endpoint"] for ep in rmap["endpoints"]}
    assert "GET /api/v1/stations/{station_id}/tanks" in ep_names
    assert "POST /api/v1/lit/ping" in ep_names
    assert "GET /health" in ep_names
    assert "/api/v1/health" not in ep_names

    sym = engine.find_symbol("/api/v1/stations/{station_id}/tanks")
    assert sym["count"] == 1
    assert sym["symbols"][0]["rel_path"] == "backend/app/routers/tanks.py"

    # Re-indexing forces rebuild cleanly without doubling prefix
    engine.index(force=True)
    ep_names_again = {ep["endpoint"] for ep in engine.repo_map()["endpoints"]}
    assert "GET /api/v1/stations/{station_id}/tanks" in ep_names_again
    assert not any("/api/v1/api/v1" in name for name in ep_names_again)


def test_model_mismatch_does_not_reembed_on_map_or_symbol(mini_repo: Path) -> None:
    from tools.project_rag.embeddings import HashNgramProvider

    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine_384 = RagEngine(config=cfg, embedder=HashNgramProvider(dim=384))
    engine_384.index()
    assert engine_384.status()["model_mismatch"] is False

    engine_256 = RagEngine(config=cfg, embedder=HashNgramProvider(dim=256))
    status = engine_256.status()
    assert status["model_mismatch"] is True

    # repo_map and find_symbol must not trigger full re-embedding
    rmap = engine_256.repo_map()
    assert rmap["stats"]["embedding_model"] == "hash-ngram:384"
    sym = engine_256.find_symbol("OutboxSyncWorker")
    assert sym["count"] >= 1
    assert engine_256.store.get_meta("embedding_model") == "hash-ngram:384"

    # Implicit refresh in search/related must not migrate the whole index either
    # (a stale MCP process and the CLI would otherwise re-embed back and forth)
    engine_256.search("OutboxSyncWorker")
    engine_256.related_files("station-edge/agzs_edge/sync.py")
    assert engine_256.store.get_meta("embedding_model") == "hash-ngram:384"
    assert engine_256.store.count_chunks_needing_embedding("hash-ngram:384") == 0
    assert "hint" in engine_256.status()

    # Explicit index() migrates
    engine_256.index()
    assert engine_256.store.get_meta("embedding_model") == "hash-ngram:256"
    assert engine_256.store.count_chunks_needing_embedding("hash-ngram:256") == 0


def test_degraded_embedder_never_overwrites_real_vectors(mini_repo: Path) -> None:
    """A model that fails to load must not replace stored vectors; they are repaired once it recovers."""
    from tools.project_rag.embeddings import HashNgramProvider

    class FlakyProvider:
        def __init__(self) -> None:
            self._real = HashNgramProvider(dim=256)
            self._fallback = HashNgramProvider(dim=384)
            self.is_fallback = False

        @property
        def model_id(self) -> str:
            return self._fallback.model_id if self.is_fallback else "fastembed:fake-real"

        @property
        def dim(self) -> int:
            return 384 if self.is_fallback else 256

        @property
        def is_semantic(self) -> bool:
            return not self.is_fallback

        def _active(self) -> HashNgramProvider:
            return self._fallback if self.is_fallback else self._real

        def embed_passages(self, texts):
            return self._active().embed_passages(texts)

        def embed_query(self, text):
            return self._active().embed_query(text)

    provider = FlakyProvider()
    engine = RagEngine(config=RagConfig(root_dir=mini_repo, embedding_backend="hash"), embedder=provider)
    engine.index()
    total = engine.store.get_stats()["chunks"]
    assert engine.store.count_chunks_needing_embedding("fastembed:fake-real") == 0

    # Model breaks: search still works (BM25), stored vectors and model meta stay intact
    provider.is_fallback = True
    res = engine.search("OutboxSyncWorker")
    assert res["count"] > 0
    assert engine.store.get_meta("embedding_model") == "fastembed:fake-real"
    assert engine.store.count_chunks_needing_embedding("fastembed:fake-real") == 0
    assert engine.status()["degraded_embedder"] is True

    # A file changes while degraded: only that file gets temporary vectors, nothing is pruned
    target = mini_repo / "station-edge" / "agzs_edge" / "sync.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# degraded edit\n", encoding="utf-8")
    os.utime(target, (time.time() + 3, time.time() + 3))
    out = engine.ensure_fresh()
    assert out is not None and out.get("degraded_embedder") is True
    assert engine.store.get_meta("embedding_model") == "fastembed:fake-real"
    pending = engine.store.count_chunks_needing_embedding("fastembed:fake-real")
    assert 0 < pending < total

    # Model recovers: the next refresh repairs only the pending chunks
    provider.is_fallback = False
    engine.ensure_fresh()
    assert engine.store.count_chunks_needing_embedding("fastembed:fake-real") == 0


def test_embedder_dims_and_offline_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import fastembed  # type: ignore[import-untyped]
    from tools.project_rag.embeddings import FastEmbedProvider, create_embedder

    from tools.project_rag.config import DEFAULT_MODEL

    assert DEFAULT_MODEL == "intfloat/multilingual-e5-large"
    assert FastEmbedProvider("intfloat/multilingual-e5-large").dim == 1024
    assert FastEmbedProvider("intfloat/multilingual-e5-small").dim == 384
    assert FastEmbedProvider("sentence-transformers/paraphrase-multilingual-mpnet-base-v2").dim == 768

    def _boom(**_kwargs):
        raise RuntimeError("offline cache miss")

    monkeypatch.setattr(fastembed, "TextEmbedding", _boom)
    cfg = RagConfig(root_dir=tmp_path, embedding_backend="auto")
    provider = create_embedder(cfg)
    assert isinstance(provider, FastEmbedProvider)
    qvec = provider.embed_query("проверка")
    assert provider.is_semantic is False
    assert provider.model_id.startswith("hash-ngram:")
    assert qvec.shape == (provider.dim,)


def test_fts_stopwords_camelcase_russian_stemming_and_class_decorators(mini_repo: Path) -> None:
    from tools.project_rag.store import build_fts_query

    fts_expr = build_fts_query("как работает OutboxSyncWorker и расхождение резервуара")
    assert '"как"' not in fts_expr
    assert '"outbox"' in fts_expr and '"sync"' in fts_expr and '"worker"' in fts_expr
    assert '"расхожд"*' in fts_expr
    assert '"резервуар"*' in fts_expr

    _write(
        mini_repo / "backend" / "app" / "domain" / "discrepancy.py",
        '''"""Учёт расхождений резервуара."""
from dataclasses import dataclass

@dataclass(frozen=True)
class DiscrepancyReport:
    """Сводка расхождений остатка резервуара."""
    delta_liters: float
''',
    )
    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()

    res = engine.search("как считается расхождение резервуара", code_only=True, top_k=5)
    assert any(r["rel_path"] == "backend/app/domain/discrepancy.py" for r in res["results"])

    sym = engine.find_symbol("DiscrepancyReport")
    assert sym["symbols"][0]["start_line"] == 4
    chunks = engine.store.get_chunks_for_files(["backend/app/domain/discrepancy.py"])
    cls_chunk = next(c for c in chunks if c["symbol_name"] == "DiscrepancyReport")
    assert "@dataclass(frozen=True)" in cls_chunk["content"]


def test_deleted_import_member_pruned_fan_in_dedup_and_frontend_pages(mini_repo: Path) -> None:
    _write(
        mini_repo / "backend" / "app" / "domain" / "helper.py",
        "def fn_a():\n    return 1\n\ndef fn_b():\n    return 2\n",
    )
    _write(
        mini_repo / "backend" / "app" / "services" / "consumer.py",
        "import app.domain.helper\nfrom app.domain.helper import fn_a, fn_b\n",
    )
    _write(
        mini_repo / "frontend" / "src" / "components" / "AdminPage.tsx",
        "export function AdminPage() { return null; }\n",
    )
    _write(
        mini_repo / "frontend" / "src" / "components" / "Dashboard.tsx",
        "export function Dashboard() { return null; }\n",
    )
    _write(
        mini_repo / "frontend" / "src" / "helper.ts",
        "export const helper = 1;\n",
    )

    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()

    rmap = engine.repo_map()
    fan_in = {m["rel_path"]: m["imported_by_count"] for m in rmap["core_modules_by_fan_in"]}
    assert fan_in.get("backend/app/domain/helper.py") == 1
    assert "frontend/src/components/AdminPage.tsx" in rmap["frontend_pages"]
    assert "frontend/src/components/Dashboard.tsx" in rmap["frontend_pages"]
    assert "frontend/src/helper.ts" not in rmap["frontend_pages"]

    # Delete target of import_member edges -> edges must be pruned cleanly
    (mini_repo / "backend" / "app" / "domain" / "helper.py").unlink()
    engine.ensure_fresh()
    rel = engine.related_files("backend/app/services/consumer.py")
    assert not any(e["dst_module"].startswith("app.domain.helper.fn_") for e in rel["imports"])


def test_cli_formatting_for_symbol_related_and_map(
    mini_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from tools.project_rag.cli import main as cli_main

    _write(
        mini_repo / "frontend" / "src" / "components" / "Landing.tsx",
        "export function Landing() { return null; }\n",
    )
    assert cli_main(["--root", str(mini_repo), "--embedder", "hash", "index"]) == 0
    capsys.readouterr()

    assert cli_main(["--root", str(mini_repo), "--embedder", "hash", "map"]) == 0
    map_out = capsys.readouterr().out
    assert "Frontend pages:" in map_out
    assert "Landing.tsx" in map_out

    assert cli_main(["--root", str(mini_repo), "--embedder", "hash", "symbol", "OutboxSyncWorker"]) == 0
    sym_out = capsys.readouterr().out
    assert "Symbol query: OutboxSyncWorker" in sym_out

    assert (
        cli_main(["--root", str(mini_repo), "--embedder", "hash", "symbol", "OutboxSyncWorker", "--json"])
        == 0
    )
    sym_json = json.loads(capsys.readouterr().out)
    assert sym_json["count"] >= 1

    assert (
        cli_main(
            ["--root", str(mini_repo), "--embedder", "hash", "related", "frontend/src/api/client.ts"]
        )
        == 0
    )
    rel_out = capsys.readouterr().out
    assert "Related files for: frontend/src/api/client.ts" in rel_out

    assert (
        cli_main(
            [
                "--root",
                str(mini_repo),
                "--embedder",
                "hash",
                "related",
                "frontend/src/api/client.ts",
                "--json",
            ]
        )
        == 0
    )
    rel_json = json.loads(capsys.readouterr().out)
    assert rel_json["rel_path"] == "frontend/src/api/client.ts"


def test_reembed_rows_keep_symbol_fields_and_cache_follows_index_token(mini_repo: Path) -> None:
    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()
    pending = engine.store.load_chunks_needing_embedding("missing-model")
    assert pending
    assert all("symbol_name" in row and "kind" in row for row in pending)
    assert any(row["symbol_name"] and row["kind"] for row in pending)

    engine.search("sensor_band_liters")
    assert engine._vec_cache is not None
    previous = engine._vec_cache[1]
    engine.store.set_meta("last_indexed_at", "2099-01-01T00:00:00+00:00")
    engine.search("sensor_band_liters", auto_refresh=False)
    assert engine._vec_cache is not None
    assert engine._vec_cache[1] == "2099-01-01T00:00:00+00:00"
    assert engine._vec_cache[1] != previous


def test_mcp_query_refreshes_text_without_passage_embeddings(mini_repo: Path) -> None:
    from tools.project_rag.mcp_server import McpServer

    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()
    model_before = engine.store.get_meta("embedding_model")
    calls = {"passages": 0}
    real_embed = engine.embedder.embed_passages

    def _count_passages(texts: list[str]):
        calls["passages"] += 1
        return real_embed(texts)

    engine.embedder.embed_passages = _count_passages  # type: ignore[method-assign]

    target = mini_repo / "station-edge" / "agzs_edge" / "sync.py"
    original = target.read_text(encoding="utf-8")
    target.write_text(original.replace("return 0", "return 0  # mcp-refresh-marker"), encoding="utf-8")
    os.utime(target, (time.time() + 5, time.time() + 5))

    server = McpServer(engine)
    resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "rag_search", "arguments": {"query": "mcp-refresh-marker", "top_k": 15}},
        }
    )
    assert resp is not None
    assert resp["result"]["isError"] is False
    chunks = engine.store.get_chunks_for_files(["station-edge/agzs_edge/sync.py"])
    assert any("mcp-refresh-marker" in c["content"] for c in chunks)
    assert calls["passages"] == 0
    assert engine.store.get_meta("embedding_model") == model_before
    pending = engine.store.count_chunks_needing_embedding(engine.embedder.model_id)
    total = engine.store.get_stats()["chunks"]
    assert 0 < pending < total
    text = resp["result"]["content"][0]["text"]
    assert "sync.py" in text


def test_status_reports_missing_embeddings_and_git_porcelain_preserves_leading_space(
    mini_repo: Path, tmp_path: Path, monkeypatch
) -> None:
    from tools.project_console.git_info import get_git_summary
    from tools.project_rag.mcp_server import McpServer

    cfg = RagConfig(root_dir=mini_repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()
    assert engine.status()["chunks_missing_embeddings"] == 0

    target = mini_repo / "station-edge" / "agzs_edge" / "sync.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# missing-emb\n", encoding="utf-8")
    os.utime(target, (time.time() + 10, time.time() + 10))

    # hash embedder marks is_semantic=False, so simulate semantic model id to test missing counter
    engine.embedder.is_semantic = True  # type: ignore[misc]
    McpServer(engine).handle_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "rag_search", "arguments": {"query": "sync"}},
        }
    )
    st = engine.status()
    assert st["chunks_missing_embeddings"] > 0
    assert "cli.py index" in st.get("hint", "")

    class _FakeProc:
        def __init__(self, stdout: str) -> None:
            self.returncode = 0
            self.stdout = stdout

    def _fake_run(cmd, **_kwargs):
        if "rev-parse" in cmd:
            return _FakeProc("main\n")
        if "status" in cmd:
            return _FakeProc(" M backend/app/main.py\n?? new.py\n")
        return _FakeProc("")

    monkeypatch.setattr("tools.project_console.git_info.subprocess.run", _fake_run)
    summary = get_git_summary(tmp_path)
    assert summary["changed_files"][0] == {"status": "M", "path": "backend/app/main.py"}

