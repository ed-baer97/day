"""CLI interface for LPG Project RAG."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

# Allow running directly as `python tools/project_rag/cli.py` from repo root
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.project_rag.config import RagConfig  # noqa: E402
from tools.project_rag.engine import RagEngine  # noqa: E402


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _format_search(res: dict) -> str:
    lines = [
        f"Query: {res['query']} | Model: {res['model_id']} | Hits: {res['count']} (tests={res['include_tests']})",
        "",
    ]
    for i, item in enumerate(res["results"], start=1):
        loc = f"{item['rel_path']}:{item['start_line']}-{item['end_line']}"
        sym = f" [{item['symbol_name']}]" if item["symbol_name"] else ""
        lines.append(
            f"{i}. {loc}{sym} ({item['subsystem']} / {item['kind']}, score={item['score']}, vec={item['vector_sim']})"
        )
        lines.append(f"   Summary: {item['summary']}")
        snippet_lines = item["snippet"].splitlines()[:12]
        for sline in snippet_lines:
            lines.append(f"   | {sline}")
        lines.append("")
    return "\n".join(lines)


def _format_map(data: dict) -> str:
    stats = data["stats"]
    lines = [
        f"Repository Map | files={stats['files']} chunks={stats['chunks']} symbols={stats['symbols']} edges={stats['edges']}",
        f"Model: {stats['embedding_model']} | Last indexed: {stats['last_indexed_at']}",
        "",
        "Subsystems:",
    ]
    for name, counts in sorted(data["subsystems"].items()):
        lines.append(f"  - {name}: {counts['files']} files, {counts['tests']} tests")
    if data["core_modules_by_fan_in"]:
        lines.append("\nCore modules (by fan-in):")
        for mod in data["core_modules_by_fan_in"][:10]:
            lines.append(f"  - {mod['rel_path']} (imported by {mod['imported_by_count']})")
    if data["endpoints"]:
        lines.append(f"\nFastAPI endpoints ({data['endpoints_count']}):")
        for ep in data["endpoints"][:25]:
            lines.append(f"  - {ep['endpoint']} -> {ep['rel_path']}:{ep['line']}")
        if len(data["endpoints"]) > 25:
            lines.append(
                f"  ... (+{len(data['endpoints']) - 25} more; use --json or --subsystem for full list)"
            )
    if data["cli_commands"]:
        lines.append("\nCLI commands:")
        for cmd in data["cli_commands"]:
            lines.append(f"  - {cmd['command']} -> {cmd['rel_path']}:{cmd['line']}")
    if data.get("frontend_pages"):
        lines.append("\nFrontend pages:")
        for page in data["frontend_pages"]:
            lines.append(f"  - {page}")
    if data["adrs"]:
        lines.append("\nADRs:")
        for adr in data["adrs"]:
            lines.append(f"  - {adr}")
    return "\n".join(lines)


def _format_symbol(res: dict) -> str:
    lines = [f"Symbol query: {res['query']} | Matches: {res['count']}", ""]
    if not res["symbols"]:
        lines.append("No matching symbols found.")
        return "\n".join(lines)
    for i, sym in enumerate(res["symbols"], start=1):
        lines.append(
            f"{i}. {sym['qualified_name']} ({sym['kind']}, {sym['subsystem']}) -> "
            f"{sym['rel_path']}:{sym['start_line']}-{sym['end_line']}"
        )
        if sym["signature"]:
            lines.append(f"   Signature: {sym['signature']}")
        if sym["docstring"]:
            lines.append(f"   Doc: {sym['docstring']}")
        if sym["imports_files"]:
            lines.append(f"   Imports: {', '.join(sym['imports_files'])}")
        if sym["imported_by"]:
            lines.append(f"   Imported by: {', '.join(sym['imported_by'])}")
        lines.append("")
    return "\n".join(lines)


def _format_related(res: dict) -> str:
    lines = [f"Related files for: {res['rel_path']}", ""]
    resolved_imports = [imp["dst_path"] for imp in res["imports"] if imp.get("dst_path")]
    external_imports = [imp["dst_module"] for imp in res["imports"] if not imp.get("dst_path")]
    if resolved_imports:
        lines.append("Imports (local):")
        for p in dict.fromkeys(resolved_imports):
            lines.append(f"  - {p}")
    if external_imports:
        lines.append(f"Imports (external/stdlib): {', '.join(dict.fromkeys(external_imports))}")
    if res["imported_by"]:
        lines.append("\nImported by:")
        for p in res["imported_by"]:
            lines.append(f"  - {p}")
    if res["symbols"]:
        lines.append(f"\nSymbols ({len(res['symbols'])}):")
        for sym in res["symbols"][:25]:
            lines.append(
                f"  - {sym['name']} ({sym['kind']}) :{sym['start_line']}-{sym['end_line']}"
            )
    if res["semantically_related"]:
        lines.append("\nSemantically related:")
        for item in res["semantically_related"]:
            lines.append(
                f"  - {item['rel_path']} ({item['subsystem']}, sim={item['similarity']}) — {item['summary']}"
            )
    return "\n".join(lines)


def _resolve_git_hooks_dir(root_dir: Path) -> Path | None:
    git_entry = root_dir / ".git"
    if git_entry.is_dir():
        return git_entry / "hooks"
    if git_entry.is_file():
        content = git_entry.read_text(encoding="utf-8", errors="replace").strip()
        if content.lower().startswith("gitdir:"):
            raw = content.split(":", 1)[1].strip()
            git_dir = Path(raw)
            if not git_dir.is_absolute():
                git_dir = (root_dir / git_dir).resolve()
            commondir_file = git_dir / "commondir"
            if commondir_file.is_file():
                common_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                common_dir = Path(common_raw)
                if not common_dir.is_absolute():
                    common_dir = (git_dir / common_dir).resolve()
                return common_dir / "hooks"
            return git_dir / "hooks"
    return None


def _install_git_hooks(root_dir: Path) -> dict:
    hooks_dir = _resolve_git_hooks_dir(root_dir)
    if hooks_dir is None:
        return {"installed": [], "message": ".git directory not found"}
    hooks_dir.mkdir(parents=True, exist_ok=True)
    marker = "# lpg-project-rag auto-index"
    end_marker = "# /lpg-project-rag auto-index"
    py_bin_quoted = shlex.quote(Path(sys.executable).as_posix())
    launcher = (
        "import os, pathlib, subprocess, sys; "
        "root = pathlib.Path(sys.argv[1]); "
        "cli = root / 'tools/project_rag/cli.py'; "
        "kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True); "
        "kw.update({'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} "
        "if os.name == 'nt' else {'start_new_session': True}); "
        "cli.is_file() and subprocess.Popen([sys.executable, str(cli), 'index', '--skip-if-locked'], cwd=str(root), **kw)"
    )
    body = (
        f"PY_BIN={py_bin_quoted}\n"
        'if [ ! -x "$PY_BIN" ]; then PY_BIN="python"; fi\n'
        'REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"\n'
        f'"$PY_BIN" -c {shlex.quote(launcher)} "$REPO_ROOT" >/dev/null 2>&1 || true\n'
    )
    snippet = f"\n{marker}\n{body}{end_marker}\n"
    installed = []
    for hook_name in ("post-commit", "post-merge", "post-checkout"):
        hook_snippet = snippet
        if hook_name == "post-checkout":
            indented = "\n".join("  " + line for line in body.rstrip().splitlines())
            hook_snippet = f'\n{marker}\nif [ "${{3:-1}}" != "0" ]; then\n{indented}\nfi\n{end_marker}\n'
        hook_path = hooks_dir / hook_name
        if hook_path.exists():
            raw = hook_path.read_bytes().decode("utf-8", errors="replace")
            existing = raw.replace("\r\n", "\n")
            if marker in existing:
                if end_marker in existing:
                    before, rest = existing.split(marker, 1)
                    after = rest.split(end_marker, 1)[1]
                    updated = before.rstrip() + "\n" + hook_snippet.lstrip() + after.lstrip("\n")
                else:
                    # Миграция старого хука без end_marker: заменяем хвост начиная с marker.
                    before = existing.split(marker, 1)[0]
                    prefix = before.rstrip()
                    updated = (prefix + "\n" if prefix else "#!/bin/sh\n") + hook_snippet.lstrip()
                if updated == raw:
                    continue
                hook_path.write_text(updated, encoding="utf-8", newline="\n")
            else:
                hook_path.write_text(
                    existing.rstrip() + "\n" + hook_snippet,
                    encoding="utf-8",
                    newline="\n",
                )
        else:
            hook_path.write_text("#!/bin/sh\n" + hook_snippet.lstrip(), encoding="utf-8", newline="\n")
        try:
            os.chmod(hook_path, hook_path.stat().st_mode | 0o111)
        except OSError:
            pass
        installed.append(str(hook_path))
    return {"installed": installed}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="project_rag", description="LPG Project RAG CLI")
    parser.add_argument("--root", type=Path, default=None, help="Repository root directory")
    parser.add_argument(
        "--embedder",
        choices=["auto", "fastembed", "hash"],
        default=None,
        help="Override embedding backend",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_idx = sub.add_parser("index", help="Build or incrementally update the RAG index")
    p_idx.add_argument("--force", action="store_true", help="Re-index all files")
    p_idx.add_argument(
        "--skip-if-locked",
        action="store_true",
        help="Exit immediately if another indexing process holds the lock",
    )
    p_idx.add_argument(
        "--embedder",
        choices=["auto", "fastembed", "hash"],
        default=None,
        dest="sub_embedder",
        help="Override embedding backend",
    )
    p_idx.add_argument("--json", action="store_true", dest="as_json")

    p_search = sub.add_parser("search", help="Hybrid semantic + lexical search")
    p_search.add_argument("query", help="Search query (Russian or English)")
    p_search.add_argument("--subsystem", default=None)
    p_search.add_argument(
        "--kinds",
        action="append",
        default=None,
        help="Filter chunk kinds (comma-separated or repeatable, e.g. function,method)",
    )
    p_search.add_argument("--code-only", action="store_true", help="Search only source code chunks")
    p_search.add_argument("--docs-only", action="store_true", help="Search only documentation chunks")
    p_search.add_argument("--max-per-file", type=int, default=2, help="Max chunks per file in results")
    p_search.add_argument("--top-k", type=int, default=8)
    p_search.add_argument("--include-tests", action="store_true")
    p_search.add_argument("--no-refresh", action="store_true")
    p_search.add_argument("--json", action="store_true", dest="as_json")

    p_sym = sub.add_parser("symbol", help="Find symbol definition and import links")
    p_sym.add_argument("name", help="Symbol name or substring")
    p_sym.add_argument("--subsystem", default=None)
    p_sym.add_argument("--limit", type=int, default=10)
    p_sym.add_argument("--no-refresh", action="store_true")
    p_sym.add_argument("--json", action="store_true", dest="as_json")

    p_rel = sub.add_parser("related", help="Show imports, reverse importers, and similar files")
    p_rel.add_argument("rel_path", help="Workspace-relative file path")
    p_rel.add_argument("--top-k", type=int, default=6)
    p_rel.add_argument("--no-refresh", action="store_true")
    p_rel.add_argument("--json", action="store_true", dest="as_json")

    p_map = sub.add_parser("map", help="Show live architectural map of the repository")
    p_map.add_argument("--subsystem", default=None)
    p_map.add_argument("--no-refresh", action="store_true")
    p_map.add_argument("--json", action="store_true", dest="as_json")

    p_status = sub.add_parser("status", help="Show RAG index status and staleness")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    sub.add_parser("install-hooks", help="Install post-commit/post-merge/post-checkout git hooks")
    sub.add_parser("mcp", help="Run the stdio MCP server")
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "mcp":
        from tools.project_rag.mcp_server import run_mcp_server

        run_mcp_server(root_dir=args.root)
        return 0

    config = RagConfig.from_env(root_dir=args.root)
    chosen_embedder = getattr(args, "sub_embedder", None) or args.embedder
    if chosen_embedder:
        config.embedding_backend = chosen_embedder

    if args.command == "install-hooks":
        res = _install_git_hooks(config.root_dir)
        _print_json(res)
        return 0

    engine = RagEngine(config=config)

    if args.command == "index":
        res = engine.index(force=args.force, skip_if_locked=args.skip_if_locked)
        _print_json(res)
        return 0

    if args.command == "search":
        parsed_kinds: list[str] | None = None
        if args.kinds:
            parsed_kinds = [
                part.strip()
                for item in args.kinds
                for part in item.split(",")
                if part.strip()
            ]
        res = engine.search(
            query=args.query,
            subsystem=args.subsystem,
            kinds=parsed_kinds or None,
            include_tests=args.include_tests,
            code_only=args.code_only,
            docs_only=args.docs_only,
            max_per_file=args.max_per_file,
            top_k=args.top_k,
            auto_refresh=not args.no_refresh,
        )
        if args.as_json:
            _print_json(res)
        else:
            print(_format_search(res))
        return 0

    if args.command == "symbol":
        res = engine.find_symbol(
            name=args.name,
            subsystem=args.subsystem,
            limit=args.limit,
            auto_refresh=not args.no_refresh,
        )
        if args.as_json:
            _print_json(res)
        else:
            print(_format_symbol(res))
        return 0

    if args.command == "related":
        res = engine.related_files(
            rel_path=args.rel_path,
            top_k=args.top_k,
            auto_refresh=not args.no_refresh,
        )
        if args.as_json:
            _print_json(res)
        else:
            print(_format_related(res))
        return 0

    if args.command == "map":
        res = engine.repo_map(subsystem=args.subsystem, auto_refresh=not args.no_refresh)
        if args.as_json:
            _print_json(res)
        else:
            print(_format_map(res))
        return 0

    if args.command == "status":
        res = engine.status()
        _print_json(res)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
