"""Import-graph resolution and live architectural map builder."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tools.project_rag.chunkers import join_route_path, normalize_search_text
from tools.project_rag.store import RagStore

_PY_PREFIXES: tuple[str, ...] = ("backend/", "station-edge/", "tools/", "")
_TS_EXTS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx", "/index.js")
_PAGE_SUFFIXES: tuple[str, ...] = ("Page.tsx", "Screen.tsx", "Page.jsx", "Screen.jsx")
_PAGE_EXACT_NAMES: frozenset[str] = frozenset({"Dashboard.tsx", "Landing.tsx"})


def _resolve_python_module(mod: str, all_paths: set[str], *, allow_parent: bool = True) -> str | None:
    """Resolve a Python dotted module name to a repository file path."""
    mod_rel = mod.replace(".", "/")
    for prefix in _PY_PREFIXES:
        cand_file = f"{prefix}{mod_rel}.py"
        if cand_file in all_paths:
            return cand_file
        cand_pkg = f"{prefix}{mod_rel}/__init__.py"
        if cand_pkg in all_paths:
            return cand_pkg
    if allow_parent and "." in mod:
        parent_rel = mod.rsplit(".", 1)[0].replace(".", "/")
        for prefix in _PY_PREFIXES:
            cand = f"{prefix}{parent_rel}.py"
            if cand in all_paths:
                return cand
            cand_pkg = f"{prefix}{parent_rel}/__init__.py"
            if cand_pkg in all_paths:
                return cand_pkg
    return None


def resolve_edge_targets(store: RagStore) -> int:
    """Resolve Python dotted imports and relative TS imports to repository file paths."""
    files_map = store.get_files_map()
    all_paths = set(files_map.keys())
    all_edges = store.get_all_edges()
    updates: list[tuple[str | None, str, str]] = []
    prune_members: list[tuple[str, str]] = []

    for edge in all_edges:
        src = edge["src_path"]
        mod = edge["dst_module"]
        edge_kind = edge["edge_kind"]
        resolved: str | None = None

        if src.endswith(".py"):
            resolved = _resolve_python_module(
                mod,
                all_paths,
                allow_parent=(edge_kind != "import_member"),
            )
        elif mod.startswith("."):
            src_dir = Path(src).parent
            base = (src_dir / mod).as_posix()
            parts: list[str] = []
            for p in base.split("/"):
                if p == "..":
                    if parts:
                        parts.pop()
                elif p and p != ".":
                    parts.append(p)
            norm_base = "/".join(parts)
            if norm_base in all_paths:
                resolved = norm_base
            else:
                for ext in _TS_EXTS:
                    cand = f"{norm_base}{ext}"
                    if cand in all_paths:
                        resolved = cand
                        break

        if edge_kind == "import_member" and resolved is None:
            prune_members.append((src, mod))
        elif resolved != edge["dst_path"]:
            updates.append((resolved, src, mod))

    if updates or prune_members:
        store.update_edge_targets(updates, prune_members)
    return len(updates)


def resolve_endpoint_prefixes(store: RagStore) -> int:
    """Apply FastAPI include_router prefixes (e.g. /api/v1) onto mounted endpoint symbols."""
    mounts = store.get_all_router_mounts()
    if not mounts:
        return 0

    files_map = store.get_files_map()
    all_paths = set(files_map.keys())
    all_edges = store.get_all_edges()

    imports_by_src: dict[str, list[str]] = {}
    for edge in all_edges:
        dst = edge["dst_path"]
        if dst:
            imports_by_src.setdefault(edge["src_path"], []).append(dst)

    attr_lookup_paths: set[str] = set()
    for m in mounts:
        if m["prefix"].startswith("$attr:"):
            src = m["src_path"]
            attr_lookup_paths.add(src)
            attr_lookup_paths.update(imports_by_src.get(src, []))

    chunks_by_file: dict[str, list[dict]] = {}
    if attr_lookup_paths:
        for ch in store.get_chunks_for_files(sorted(attr_lookup_paths)):
            chunks_by_file.setdefault(ch["rel_path"], []).append(ch)

    def _resolve_attr_value(src_path: str, attr_name: str) -> str:
        pat = re.compile(rf"""\b{re.escape(attr_name)}\s*(?::\s*str\s*)?=\s*["'](/[^"']*)["']""")
        search_files = [src_path, *imports_by_src.get(src_path, [])]
        for fpath in search_files:
            for ch in chunks_by_file.get(fpath, []):
                m = pat.search(ch["content"])
                if m:
                    return m.group(1)
        return ""

    mount_prefixes: dict[str, str] = {}
    for m in mounts:
        dst_path = _resolve_python_module(m["target_module"], all_paths, allow_parent=True)
        if not dst_path:
            continue
        raw_prefix = m["prefix"]
        resolved_prefix = (
            _resolve_attr_value(m["src_path"], raw_prefix[6:])
            if raw_prefix.startswith("$attr:")
            else raw_prefix
        )
        if resolved_prefix and dst_path not in mount_prefixes:
            mount_prefixes[dst_path] = resolved_prefix

    endpoints = store.query_symbols(kind="endpoint", limit=1000)
    if not endpoints:
        return 0

    ep_files = sorted({ep["rel_path"] for ep in endpoints})
    ep_chunks_by_file: dict[str, list[dict]] = {}
    for ch in store.get_chunks_for_files(ep_files):
        ep_chunks_by_file.setdefault(ch["rel_path"], []).append(ch)

    symbol_updates: list[tuple[str, str, str, str]] = []
    chunk_updates: list[tuple[str, str, str]] = []
    seen_chunk_ids: set[str] = set()

    for ep in endpoints:
        try:
            extra = json.loads(ep.get("extra_json") or "{}")
        except json.JSONDecodeError:
            extra = {}
        method = str(extra.get("method") or (ep["name"].split(" ", 1)[0] if " " in ep["name"] else ""))
        raw_path = str(
            extra.get("raw_path")
            or extra.get("path")
            or (ep["name"].split(" ", 1)[1] if " " in ep["name"] else ep["name"])
        )
        handler = str(
            extra.get("handler")
            or (ep["qualified_name"].split(" -> ", 1)[1] if " -> " in ep["qualified_name"] else "")
        )

        mount_prefix = mount_prefixes.get(ep["rel_path"], "").strip().rstrip("/")
        if mount_prefix and raw_path != mount_prefix and not raw_path.startswith(f"{mount_prefix}/"):
            full_path = join_route_path(mount_prefix, raw_path)
        else:
            full_path = raw_path

        new_name = f"{method} {full_path}".strip()
        new_qname = f"{new_name} -> {handler}" if handler else new_name
        new_extra = json.dumps(
            {
                "method": method,
                "path": full_path,
                "raw_path": raw_path,
                "handler": handler,
            },
            ensure_ascii=False,
        )

        if (new_name, new_qname, new_extra) != (ep["name"], ep["qualified_name"], ep["extra_json"]):
            symbol_updates.append((new_name, new_qname, new_extra, ep["symbol_id"]))
            old_label = f"Endpoint {ep['name']}"
            raw_label = f"Endpoint {method} {raw_path}".strip()
            new_label = f"Endpoint {new_name}"
            for ch in ep_chunks_by_file.get(ep["rel_path"], []):
                if ch["chunk_id"] in seen_chunk_ids:
                    continue
                if (
                    ch["kind"] in ("function", "method")
                    and int(ch["start_line"]) >= int(ep["start_line"])
                    and int(ch["end_line"]) <= int(ep["end_line"])
                    and ch["summary"].startswith("Endpoint ")
                ):
                    summary = ch["summary"]
                    if old_label in summary:
                        new_summary = summary.replace(old_label, new_label, 1)
                    elif raw_label in summary:
                        new_summary = summary.replace(raw_label, new_label, 1)
                    else:
                        continue
                    if new_summary != summary:
                        seen_chunk_ids.add(ch["chunk_id"])
                        new_search_text = normalize_search_text(
                            f"{ch['rel_path']}\n{new_summary}\n{ch['content']}"
                        )
                        chunk_updates.append((new_summary, new_search_text, ch["chunk_id"]))

    if symbol_updates or chunk_updates:
        store.update_endpoint_symbols_and_chunks(symbol_updates, chunk_updates)
    return len(symbol_updates)


def _is_frontend_page(rel_path: str) -> bool:
    if not rel_path.endswith((".tsx", ".jsx")):
        return False
    if "/pages/" in rel_path:
        return True
    fname = rel_path.rsplit("/", 1)[-1]
    return fname.endswith(_PAGE_SUFFIXES) or fname in _PAGE_EXACT_NAMES


def build_live_map(store: RagStore, subsystem: str | None = None) -> dict:
    """Build a structured architectural overview directly from the indexed repository."""
    files_map = store.get_files_map()
    stats = store.get_stats()

    subsystems_summary: dict[str, dict[str, int]] = {}
    for fmeta in files_map.values():
        if subsystem and fmeta.subsystem != subsystem:
            continue
        bucket = subsystems_summary.setdefault(
            fmeta.subsystem, {"files": 0, "tests": 0}
        )
        if fmeta.is_test:
            bucket["tests"] += 1
        else:
            bucket["files"] += 1

    # Compute highest fan-in (most imported) modules, deduplicating edges per importing file
    in_importers: dict[str, set[str]] = {}
    for edge in store.get_all_edges():
        dst = edge["dst_path"]
        if not dst:
            continue
        if subsystem and dst in files_map and files_map[dst].subsystem != subsystem:
            continue
        in_importers.setdefault(dst, set()).add(edge["src_path"])

    core_modules = [
        {"rel_path": path, "imported_by_count": len(srcs)}
        for path, srcs in sorted(in_importers.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:15]
    ]

    endpoints = [
        {
            "endpoint": s["name"],
            "handler": s["qualified_name"],
            "rel_path": s["rel_path"],
            "line": s["start_line"],
        }
        for s in store.query_symbols(kind="endpoint", subsystem=subsystem, limit=200)
    ]

    cli_commands = [
        {
            "command": s["name"],
            "rel_path": s["rel_path"],
            "line": s["start_line"],
        }
        for s in store.query_symbols(kind="cli_command", subsystem=subsystem, limit=100)
    ]

    adrs = sorted(
        f.rel_path
        for f in files_map.values()
        if f.subsystem == "adr" and f.rel_path.endswith(".md")
    )

    frontend_pages = sorted(
        f.rel_path
        for f in files_map.values()
        if f.subsystem == "frontend" and not f.is_test and _is_frontend_page(f.rel_path)
    )

    return {
        "stats": stats,
        "subsystems": subsystems_summary,
        "core_modules_by_fan_in": core_modules,
        "endpoints_count": len(endpoints),
        "endpoints": endpoints,
        "cli_commands": cli_commands,
        "frontend_pages": frontend_pages,
        "adrs": adrs,
    }
