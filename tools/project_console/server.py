"""FastAPI server for the local LPG Project Dev Control Center."""

from __future__ import annotations

import argparse
import re
import sys
import webbrowser
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.project_console import __version__  # noqa: E402
from tools.project_console.git_info import get_git_summary  # noqa: E402
from tools.project_console.runners import ProcessManager  # noqa: E402
from tools.project_rag.config import RagConfig  # noqa: E402
from tools.project_rag.engine import RagEngine  # noqa: E402

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_SLUG_RE = re.compile(r"[^a-z0-9-]+")


class AdrCreateIn(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    slug: str = Field(min_length=2, max_length=60)
    modules: str = Field(default="backend/app/...", max_length=200)
    context: str = Field(min_length=5, max_length=4000)
    decision: str = Field(min_length=5, max_length=4000)
    consequences: str = Field(default="", max_length=4000)


class ReindexIn(BaseModel):
    force: bool = False


def _safe_adr_path(root_dir: Path, filename: str) -> Path:
    adr_dir = (root_dir / "docs" / "adr").resolve()
    if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".md"):
        raise HTTPException(status_code=400, detail="Некорректное имя файла ADR")
    target = (adr_dir / filename).resolve()
    if target.parent != adr_dir:
        raise HTTPException(status_code=400, detail="Недопустимый путь ADR")
    return target


def _list_adrs(root_dir: Path) -> list[dict[str, Any]]:
    adr_dir = root_dir / "docs" / "adr"
    if not adr_dir.is_dir():
        return []
    items = []
    for path in sorted(adr_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        title = path.stem
        for line in text.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
        items.append(
            {
                "filename": path.name,
                "rel_path": f"docs/adr/{path.name}",
                "title": title,
                "size_bytes": path.stat().st_size,
            }
        )
    return items


def _build_dependency_graph(
    engine: RagEngine,
    subsystem: str | None = None,
    max_nodes: int = 90,
) -> dict[str, Any]:
    """Build a filtered node/edge payload for the interactive SVG dependency graph."""
    files_map = engine.store.get_files_map()
    all_edges = engine.store.get_all_edges()

    filtered_edges: list[tuple[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()
    in_deg: dict[str, int] = {}
    out_deg: dict[str, int] = {}

    for edge in all_edges:
        src = edge["src_path"]
        dst = edge["dst_path"]
        if not dst or src == dst or (src, dst) in seen_edges:
            continue
        src_meta = files_map.get(src)
        dst_meta = files_map.get(dst)
        if not src_meta or not dst_meta:
            continue
        if src_meta.is_test or dst_meta.is_test:
            continue
        if subsystem and subsystem != "all":
            if src_meta.subsystem != subsystem and dst_meta.subsystem != subsystem:
                continue
        seen_edges.add((src, dst))
        filtered_edges.append((src, dst))
        out_deg[src] = out_deg.get(src, 0) + 1
        in_deg[dst] = in_deg.get(dst, 0) + 1

    # Rank nodes by total degree (fan-in weighted higher) and keep top max_nodes
    node_scores: dict[str, int] = {}
    for src, dst in filtered_edges:
        node_scores[src] = in_deg.get(src, 0) * 2 + out_deg.get(src, 0)
        node_scores[dst] = in_deg.get(dst, 0) * 2 + out_deg.get(dst, 0)

    selected_paths = {
        p
        for p, _ in sorted(node_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:max_nodes]
    }
    nodes = [
        {
            "id": p,
            "label": Path(p).name,
            "subsystem": files_map[p].subsystem,
            "language": files_map[p].language,
            "in_degree": in_deg.get(p, 0),
            "out_degree": out_deg.get(p, 0),
        }
        for p in sorted(selected_paths)
    ]
    links = [
        {"source": s, "target": d}
        for s, d in filtered_edges
        if s in selected_paths and d in selected_paths
    ]
    return {
        "subsystem": subsystem or "all",
        "total_nodes": len(nodes),
        "total_links": len(links),
        "nodes": nodes,
        "links": links,
    }


def create_console_app(
    root_dir: Path | None = None,
    engine: RagEngine | None = None,
) -> FastAPI:
    """Construct the FastAPI Dev Control Center application."""
    config = RagConfig.from_env(root_dir=root_dir)
    rag_engine = engine or RagEngine(config=config)
    pm = ProcessManager(config.root_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            pm.stop_all()

    app = FastAPI(title="LPG Project Control Center", version=__version__, lifespan=lifespan)
    app.state.engine = rag_engine
    app.state.pm = pm
    app.state.root_dir = config.root_dir

    @app.middleware("http")
    async def localhost_csrf_guard(request: Request, call_next):
        req_host = (request.headers.get("host") or "").strip().lower()
        if req_host:
            host_only = req_host.split("]", 1)[0].lstrip("[") if req_host.startswith("[") else req_host.partition(":")[0]
            if host_only not in {"localhost", "127.0.0.1", "::1"}:
                return JSONResponse(status_code=403, content={"detail": "Untrusted Host header blocked"})
        if request.method == "POST":
            ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            if ctype in {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Form-encoded POST blocked (JSON required)"},
                )
            sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Cross-site POST blocked"})
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                parsed_origin = urlparse(origin)
                origin_host = (parsed_origin.hostname or "").lower()
                if origin_host not in {"localhost", "127.0.0.1", "::1"}:
                    return JSONResponse(status_code=403, content={"detail": "Cross-origin POST blocked"})
                if req_host and parsed_origin.netloc.lower() != req_host:
                    return JSONResponse(status_code=403, content={"detail": "Cross-port POST blocked"})
        return await call_next(request)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__, "root_dir": str(config.root_dir)}

    @app.get("/api/overview")
    def overview() -> dict:
        status = rag_engine.status()
        rmap = rag_engine.repo_map(auto_refresh=False)
        git = get_git_summary(config.root_dir)
        return {
            "rag_status": status,
            "repo_map": rmap,
            "git": git,
            "services": pm.list_services(),
            "checks": pm.list_checks(),
            "adrs": _list_adrs(config.root_dir),
        }

    @app.get("/api/rag/status")
    def rag_status() -> dict:
        return rag_engine.status()

    @app.post("/api/rag/reindex")
    def rag_reindex(body: ReindexIn) -> dict:
        return rag_engine.index(force=body.force)

    @app.get("/api/rag/map")
    def rag_map(subsystem: str | None = Query(default=None)) -> dict:
        sub = None if not subsystem or subsystem == "all" else subsystem
        return rag_engine.repo_map(subsystem=sub, auto_refresh=False)

    @app.get("/api/rag/search")
    def rag_search(
        q: str = Query(min_length=1),
        subsystem: str | None = Query(default=None),
        top_k: int = Query(default=8, ge=1, le=25),
        include_tests: bool = Query(default=False),
    ) -> dict:
        sub = None if not subsystem or subsystem == "all" else subsystem
        return rag_engine.search(
            query=q,
            subsystem=sub,
            top_k=top_k,
            include_tests=include_tests,
            auto_refresh=True,
            refresh_embeddings=False,
        )

    @app.get("/api/rag/symbol")
    def rag_symbol(
        name: str = Query(min_length=1),
        subsystem: str | None = Query(default=None),
        limit: int = Query(default=12, ge=1, le=30),
    ) -> dict:
        sub = None if not subsystem or subsystem == "all" else subsystem
        return rag_engine.find_symbol(name=name, subsystem=sub, limit=limit, auto_refresh=False)

    @app.get("/api/rag/related")
    def rag_related(
        path: str = Query(min_length=1),
        top_k: int = Query(default=6, ge=1, le=20),
    ) -> dict:
        return rag_engine.related_files(rel_path=path, top_k=top_k, auto_refresh=False)

    @app.get("/api/rag/graph")
    def rag_graph(
        subsystem: str | None = Query(default="all"),
        max_nodes: int = Query(default=80, ge=10, le=180),
    ) -> dict:
        return _build_dependency_graph(rag_engine, subsystem=subsystem, max_nodes=max_nodes)

    @app.get("/api/adrs")
    def adrs_list() -> list[dict]:
        return _list_adrs(config.root_dir)

    @app.get("/api/adrs/{filename}")
    def adr_read(filename: str) -> dict:
        target = _safe_adr_path(config.root_dir, filename)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="ADR не найден")
        return {
            "filename": target.name,
            "rel_path": f"docs/adr/{target.name}",
            "content": target.read_text(encoding="utf-8", errors="replace"),
        }

    @app.post("/api/adrs")
    def adr_create(body: AdrCreateIn) -> dict:
        adr_dir = config.root_dir / "docs" / "adr"
        adr_dir.mkdir(parents=True, exist_ok=True)
        existing_nums = []
        for p in adr_dir.glob("*.md"):
            m = re.match(r"^(\d{4})-", p.name)
            if m:
                existing_nums.append(int(m.group(1)))
        next_num = max(existing_nums, default=0) + 1
        clean_slug = _SLUG_RE.sub("-", body.slug.strip().lower()).strip("-") or "decision"
        filename = f"{next_num:04d}-{clean_slug}.md"
        target = _safe_adr_path(config.root_dir, filename)
        md = (
            f"# {next_num:04d}. {body.title.strip()}\n\n"
            f"- **Дата:** {date.today().isoformat()}\n"
            f"- **Статус:** Принято\n"
            f"- **Затрагиваемые модули:** `{body.modules.strip()}`\n\n"
            f"## Контекст\n\n{body.context.strip()}\n\n"
            f"## Решение\n\n{body.decision.strip()}\n\n"
            f"## Последствия и инварианты\n\n"
            f"{body.consequences.strip() or 'Соблюдать архитектурные границы проекта и обновлять тесты.'}\n"
        )
        target.write_text(md, encoding="utf-8")
        rag_engine.index(force=False)
        return {
            "filename": filename,
            "rel_path": f"docs/adr/{filename}",
            "content": md,
        }

    @app.get("/api/git")
    def git_status() -> dict:
        return get_git_summary(config.root_dir)

    @app.get("/api/services")
    def services_list() -> list[dict]:
        return pm.list_services()

    @app.get("/api/services/{service_id}")
    def service_detail(service_id: str) -> dict:
        try:
            return pm.get_service(service_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/services/{service_id}/start")
    def service_start(service_id: str) -> dict:
        try:
            return pm.start_service(service_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/services/{service_id}/stop")
    def service_stop(service_id: str) -> dict:
        try:
            return pm.stop_service(service_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/checks")
    def checks_list() -> list[dict]:
        return pm.list_checks()

    @app.get("/api/checks/{check_id}")
    def check_detail(check_id: str) -> dict:
        try:
            return pm.get_check(check_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/checks/{check_id}/run")
    def check_run(check_id: str) -> dict:
        try:
            return pm.run_check(check_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/checks/{check_id}/stop")
    def check_stop(check_id: str) -> dict:
        try:
            return pm.stop_check(check_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(_STATIC_DIR / "favicon.svg", media_type="image/svg+xml")

    @app.get("/")
    def index_page() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html")

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LPG Project Control Center (Local Web GUI)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open browser automatically")
    args = parser.parse_args(argv)

    import uvicorn

    url = f"http://{args.host}:{args.port}"
    print(f"LPG Project Control Center -> {url}", flush=True)
    if args.open:
        webbrowser.open(url)
    uvicorn.run(create_console_app(), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
