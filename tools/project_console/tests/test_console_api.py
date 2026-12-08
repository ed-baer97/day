"""API and security tests for LPG Project Control Center."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tools.project_console.server import create_console_app
from tools.project_rag.config import RagConfig
from tools.project_rag.engine import RagEngine


def _make_sample_repo(tmp_path: Path) -> Path:
    (tmp_path / "backend" / "app" / "domain").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "routers").mkdir(parents=True)
    (tmp_path / "docs" / "adr").mkdir(parents=True)

    (tmp_path / "backend" / "app" / "domain" / "balance.py").write_text(
        '"""Tank balance module."""\n\ndef compute_balance(a: float, b: float) -> float:\n    return a - b\n',
        encoding="utf-8",
    )
    (tmp_path / "backend" / "app" / "routers" / "balance.py").write_text(
        'from fastapi import APIRouter\nfrom app.domain.balance import compute_balance\n\n'
        'router = APIRouter()\n\n@router.get("/balance")\ndef get_balance():\n    return compute_balance(10, 2)\n',
        encoding="utf-8",
    )
    (tmp_path / "docs" / "adr" / "0001-init.md").write_text(
        "# 0001. Initial ADR\n\n## Контекст\nБазовая архитектура.\n",
        encoding="utf-8",
    )
    return tmp_path


def test_console_api_overview_search_graph_and_adrs(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    cfg = RagConfig(root_dir=repo, embedding_backend="hash")
    engine = RagEngine(config=cfg)
    engine.index()

    app = create_console_app(root_dir=repo, engine=engine)
    assert TestClient(app, base_url="http://evil.example.com").get("/").status_code == 403
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    # Index HTML & health
    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["status"] == "ok"

    # Overview & RAG endpoints
    ov = client.get("/api/overview")
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["rag_status"]["stats"]["files"] == 3
    assert len(ov_data["services"]) >= 3
    assert len(ov_data["checks"]) >= 4

    search = client.get("/api/rag/search", params={"q": "compute_balance"})
    assert search.status_code == 200
    assert search.json()["count"] >= 1

    sym = client.get("/api/rag/symbol", params={"name": "compute_balance"})
    assert sym.status_code == 200
    assert sym.json()["count"] >= 1

    graph = client.get("/api/rag/graph", params={"subsystem": "backend"})
    assert graph.status_code == 200
    gdata = graph.json()
    assert gdata["total_nodes"] == 2
    assert gdata["total_links"] == 1

    # ADR read, path traversal protection, and ADR creation
    assert client.get("/api/adrs/0001-init.md").status_code == 200
    assert client.get("/api/adrs/..%2F..%2Fsecret.md").status_code in (400, 404)
    assert client.get("/api/adrs/..secret.md").status_code == 400

    created = client.post(
        "/api/adrs",
        json={
            "title": "Тестовое решение",
            "slug": "test-decision",
            "modules": "backend/app/domain/balance.py",
            "context": "Нужно зафиксировать тестовое правило.",
            "decision": "Принимаем тестовое правило.",
        },
    )
    assert created.status_code == 200
    assert created.json()["filename"] == "0002-test-decision.md"
    assert (repo / "docs" / "adr" / "0002-test-decision.md").is_file()

    # Unknown preset returns 404 (whitelist enforcement)
    assert client.post("/api/services/rm-rf/start").status_code == 404
    assert client.post("/api/checks/arbitrary/run").status_code == 404

    # HTML form Content-Type POST is blocked against cross-site form CSRF
    form_post = client.post(
        "/api/services/backend_api/start",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        content="a=1",
    )
    assert form_post.status_code == 403
