"""Language-aware chunkers, AST symbol extractors, and dependency edge parsers."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from tools.project_rag.config import RagConfig, classify_subsystem, is_test_path

_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])|([A-Z]+)([A-Z][a-z])")
_TOKEN_SPLIT_RE = re.compile(r"[A-Za-z0-9_\u0400-\u04FF]+")
_TS_IMPORT_RE = re.compile(
    r"""^\s*import\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["']([^"']+)["']""",
    re.MULTILINE,
)
_TS_DECL_RE = re.compile(
    r"""^(?:export\s+(?:default\s+)?)?(?:async\s+)?"""
    r"""(function|class|interface|type|const|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"""
)
_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "options", "head", "api_route"})


@dataclass(slots=True)
class ChunkRecord:
    """A searchable text/code segment belonging to one file."""

    chunk_id: str
    rel_path: str
    subsystem: str
    kind: str
    symbol_name: str
    start_line: int
    end_line: int
    summary: str
    content: str
    search_text: str
    is_test: bool


@dataclass(slots=True)
class SymbolRecord:
    """A named code symbol, FastAPI route, CLI command, or heading."""

    symbol_id: str
    rel_path: str
    subsystem: str
    kind: str
    name: str
    qualified_name: str
    signature: str
    docstring: str
    start_line: int
    end_line: int
    extra_json: str = "{}"


@dataclass(slots=True)
class EdgeRecord:
    """A directed import/dependency edge from one file to another module."""

    src_path: str
    dst_module: str
    dst_path: str | None
    edge_kind: str = "import"


@dataclass(slots=True)
class RouterMountRecord:
    """A FastAPI include_router mount connecting an app/router file to a target module."""

    src_path: str
    target_module: str
    prefix: str
    router_attr: str = ""


def make_id(*parts: str) -> str:
    """Create a deterministic short SHA-1 identifier."""
    h = hashlib.sha1("::".join(parts).encode("utf-8")).hexdigest()
    return h[:20]


def normalize_search_text(text: str) -> str:
    """Augment text with space-split camelCase and snake_case tokens for FTS5."""
    extra_tokens: list[str] = []
    seen: set[str] = set()
    for token in _TOKEN_SPLIT_RE.findall(text):
        if "_" in token or any(c.isupper() for c in token[1:]):
            expanded = _CAMEL_RE.sub(
                lambda m: f"{m.group(1) or m.group(3)} {m.group(2) or m.group(4)}",
                token,
            )
            expanded = expanded.replace("_", " ").strip().lower()
            if expanded and expanded != token.lower() and expanded not in seen:
                seen.add(expanded)
                extra_tokens.append(expanded)
    if not extra_tokens:
        return text
    return f"{text}\n" + " ".join(extra_tokens)


def split_with_overlap(
    text: str,
    base_start_line: int,
    max_chars: int,
    overlap_chars: int,
) -> list[tuple[int, int, str]]:
    """Split text into line-aligned chunks within max_chars preserving line numbers."""
    lines = text.splitlines()
    if not lines:
        return []
    if len(text) <= max_chars:
        return [(base_start_line, base_start_line + len(lines) - 1, text)]

    segments: list[tuple[int, int, str]] = []
    idx = 0
    total = len(lines)
    while idx < total:
        cur_chars = 0
        end = idx
        while end < total:
            line_len = len(lines[end]) + 1
            if end > idx and cur_chars + line_len > max_chars:
                break
            cur_chars += line_len
            end += 1
        chunk_text = "\n".join(lines[idx:end])
        segments.append(
            (base_start_line + idx, base_start_line + end - 1, chunk_text)
        )
        if end >= total:
            break
        # Step back to achieve character overlap
        overlap = 0
        next_idx = end
        while next_idx > idx + 1 and overlap < overlap_chars:
            next_idx -= 1
            overlap += len(lines[next_idx]) + 1
        idx = max(idx + 1, next_idx)
    return segments


def _window_chunks(
    rel_path: str,
    subsystem: str,
    text: str,
    is_test: bool,
    kind: str,
    window_lines: int = 70,
    overlap_lines: int = 10,
    max_chars: int = 2000,
) -> list[ChunkRecord]:
    """Fallback sliding-window chunker preserving exact 1-based line ranges."""
    lines = text.splitlines()
    if not lines:
        return []
    chunks: list[ChunkRecord] = []
    step = max(1, window_lines - overlap_lines)
    idx = 0
    part = 0
    while idx < len(lines):
        end = min(len(lines), idx + window_lines)
        block = "\n".join(lines[idx:end])
        for sub_idx, (s_line, e_line, sub_text) in enumerate(
            split_with_overlap(block, idx + 1, max_chars, 200)
        ):
            summary = f"{rel_path}:{s_line}-{e_line}"
            chunks.append(
                ChunkRecord(
                    chunk_id=make_id(rel_path, kind, str(part), str(sub_idx), str(s_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind=kind,
                    symbol_name="",
                    start_line=s_line,
                    end_line=e_line,
                    summary=summary,
                    content=sub_text,
                    search_text=normalize_search_text(f"{rel_path}\n{sub_text}"),
                    is_test=is_test,
                )
            )
        part += 1
        if end >= len(lines):
            break
        idx += step
    return chunks


def _doc_summary(node: ast.AST, max_chars: int = 320) -> str:
    doc = (
        ast.get_docstring(node)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        else None
    )
    if not doc:
        return ""
    collapsed = " ".join(part.strip() for part in doc.splitlines() if part.strip())
    if len(collapsed) <= max_chars:
        return collapsed
    cut = collapsed[:max_chars].rsplit(" ", 1)[0].strip()
    return (cut or collapsed[:max_chars]).rstrip(".,;:") + "..."


def _first_doc_line(node: ast.AST) -> str:
    return _doc_summary(node)


def _format_py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    args = [a.arg for a in node.args.posonlyargs + node.args.args]
    if node.args.vararg:
        args.append(f"*{node.args.vararg.arg}")
    args.extend(a.arg for a in node.args.kwonlyargs)
    if node.args.kwarg:
        args.append(f"**{node.args.kwarg.arg}")
    ret = ""
    if node.returns is not None:
        try:
            ret = f" -> {ast.unparse(node.returns)}"
        except Exception:
            ret = ""
    return f"{prefix}{node.name}({', '.join(args)}){ret}"


def join_route_path(prefix: str, route_path: str) -> str:
    clean_prefix = prefix.strip().rstrip("/")
    clean_route = route_path.strip()
    if not clean_prefix:
        return clean_route
    if not clean_route:
        return clean_prefix
    return f"{clean_prefix}/{clean_route.lstrip('/')}"


def _join_route_path(prefix: str, route_path: str) -> str:
    return join_route_path(prefix, route_path)


def _extract_router_prefixes(tree: ast.Module) -> dict[str, str]:
    prefixes: dict[str, str] = {}
    for stmt in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(stmt, ast.Assign):
            targets = list(stmt.targets)
            value = stmt.value
        elif isinstance(stmt, ast.AnnAssign):
            targets = [stmt.target]
            value = stmt.value
        if not isinstance(value, ast.Call):
            continue
        func = value.func
        is_api_router = (isinstance(func, ast.Name) and func.id == "APIRouter") or (
            isinstance(func, ast.Attribute) and func.attr == "APIRouter"
        )
        if not is_api_router:
            continue
        prefix = ""
        for kw in value.keywords:
            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                prefix = kw.value.value
                break
        if prefix:
            for target in targets:
                if isinstance(target, ast.Name):
                    prefixes[target.id] = prefix
    return prefixes


def _extract_fastapi_route(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    router_prefixes: dict[str, str] | None = None,
) -> tuple[str, str] | None:
    for dec in node.decorator_list:
        if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
            continue
        method = dec.func.attr.lower()
        if method not in _HTTP_METHODS:
            continue
        route_path = ""
        if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
            route_path = dec.args[0].value
        else:
            for kw in dec.keywords:
                if kw.arg == "path" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    route_path = kw.value.value
                    break
        var_name = dec.func.value.id if isinstance(dec.func.value, ast.Name) else ""
        prefix = (router_prefixes or {}).get(var_name, "")
        full_path = _join_route_path(prefix, route_path)
        method_label = "ROUTE" if method == "api_route" else method.upper()
        if full_path:
            return method_label, full_path
    return None


def _resolve_relative_python_import(rel_path: str, module: str | None, level: int) -> str:
    if level == 0:
        return module or ""
    parts = rel_path.replace("\\", "/").split("/")[:-1]
    # Walk up (level - 1) package directories
    up = max(0, level - 1)
    if up <= len(parts):
        base_parts = parts[: len(parts) - up] if up else parts
    else:
        base_parts = []
    # Strip top-level repo roots like backend/ or station-edge/ so package resolution stays canonical
    if base_parts and base_parts[0] in ("backend", "station-edge"):
        base_parts = base_parts[1:]
    prefix = ".".join(base_parts)
    if module:
        return f"{prefix}.{module}" if prefix else module
    return prefix


def _resolve_expr_prefix(expr: ast.expr, bindings: dict[str, str]) -> str:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name):
        return bindings.get(expr.id, "")
    if isinstance(expr, ast.Attribute):
        return f"$attr:{expr.attr}"
    return ""


def _resolve_router_arg(arg: ast.expr, import_aliases: dict[str, str]) -> tuple[str, str]:
    if isinstance(arg, ast.Name):
        target = import_aliases.get(arg.id, "")
        return target, ""
    if isinstance(arg, ast.Attribute):
        parts: list[str] = []
        cur: ast.expr | None = arg
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            parts.append(cur.id)
            parts.reverse()
            # e.g. stations.router -> import_aliases["stations"], attr="router"
            if len(parts) >= 2:
                mod_key = ".".join(parts[:-1])
                if mod_key in import_aliases:
                    return import_aliases[mod_key], parts[-1]
                if parts[0] in import_aliases:
                    return import_aliases[parts[0]], parts[-1]
    return "", ""


def _extract_router_mounts_from_tree(
    tree: ast.Module,
    rel_path: str,
    import_aliases: dict[str, str],
) -> list[RouterMountRecord]:
    mounts: list[RouterMountRecord] = []
    seen: set[tuple[str, str]] = set()

    def _visit_call(call: ast.Call, bindings: dict[str, str]) -> None:
        if isinstance(call.func, ast.Attribute) and call.func.attr == "include_router" and call.args:
            target_mod, router_attr = _resolve_router_arg(call.args[0], import_aliases)
            prefix = ""
            for kw in call.keywords:
                if kw.arg == "prefix":
                    prefix = _resolve_expr_prefix(kw.value, bindings)
                    break
            if target_mod and prefix and (target_mod, prefix) not in seen:
                seen.add((target_mod, prefix))
                mounts.append(
                    RouterMountRecord(
                        src_path=rel_path,
                        target_module=target_mod,
                        prefix=prefix,
                        router_attr=router_attr,
                    )
                )

    def _walk_stmts(stmts: list[ast.stmt], bindings: dict[str, str]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.Assign) and stmt.value is not None:
                val = _resolve_expr_prefix(stmt.value, bindings)
                if val:
                    for tgt in stmt.targets:
                        if isinstance(tgt, ast.Name):
                            bindings[tgt.id] = val
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                val = _resolve_expr_prefix(stmt.value, bindings)
                if val and isinstance(stmt.target, ast.Name):
                    bindings[stmt.target.id] = val
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _walk_stmts(stmt.body, dict(bindings))
                continue
            elif isinstance(stmt, ast.ClassDef):
                _walk_stmts(stmt.body, dict(bindings))
                continue

            child_bodies = [
                cb
                for cb in (
                    getattr(stmt, "body", None),
                    getattr(stmt, "orelse", None),
                    getattr(stmt, "finalbody", None),
                )
                if isinstance(cb, list)
            ]
            handlers = [
                h.body
                for h in (getattr(stmt, "handlers", []) or [])
                if isinstance(h, ast.ExceptHandler)
            ]
            if child_bodies or handlers:
                for cb in child_bodies:
                    _walk_stmts(cb, bindings)
                for hb in handlers:
                    _walk_stmts(hb, bindings)
            else:
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Call):
                        _visit_call(sub, bindings)

    _walk_stmts(tree.body, {})
    return mounts


def _parse_python_full(
    rel_path: str,
    subsystem: str,
    text: str,
    is_test: bool,
    config: RagConfig,
) -> tuple[list[ChunkRecord], list[SymbolRecord], list[EdgeRecord], list[RouterMountRecord]]:
    """Parse Python source via AST into chunks, symbols, import edges, and router mounts."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return (
            _window_chunks(rel_path, subsystem, text, is_test, "python_fallback", max_chars=config.max_chunk_chars),
            [],
            [],
            [],
        )

    lines = text.splitlines()
    router_prefixes = _extract_router_prefixes(tree)
    chunks: list[ChunkRecord] = []
    symbols: list[SymbolRecord] = []
    edges: list[EdgeRecord] = []
    seen_edges: set[str] = set()
    import_aliases: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local_name = alias.asname or alias.name
                import_aliases[local_name] = alias.name
                if alias.name not in seen_edges:
                    seen_edges.add(alias.name)
                    edges.append(EdgeRecord(src_path=rel_path, dst_module=alias.name, dst_path=None))
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_relative_python_import(rel_path, node.module, node.level)
            if resolved and resolved not in seen_edges:
                seen_edges.add(resolved)
                edges.append(EdgeRecord(src_path=rel_path, dst_module=resolved, dst_path=None))
            if resolved:
                for alias in node.names:
                    if alias.name != "*":
                        local_name = alias.asname or alias.name
                        member_mod = f"{resolved}.{alias.name}"
                        import_aliases[local_name] = member_mod
                        if member_mod not in seen_edges:
                            seen_edges.add(member_mod)
                            edges.append(
                                EdgeRecord(
                                    src_path=rel_path,
                                    dst_module=member_mod,
                                    dst_path=None,
                                    edge_kind="import_member",
                                )
                            )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "add_parser" and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    cmd_name = arg0.value
                    s_line = getattr(node, "lineno", 1)
                    e_line = getattr(node, "end_lineno", s_line)
                    symbols.append(
                        SymbolRecord(
                            symbol_id=make_id(rel_path, "cli_command", cmd_name, str(s_line)),
                            rel_path=rel_path,
                            subsystem=subsystem,
                            kind="cli_command",
                            name=cmd_name,
                            qualified_name=f"{rel_path}:{cmd_name}",
                            signature=f"CLI command: {cmd_name}",
                            docstring="",
                            start_line=s_line,
                            end_line=e_line,
                        )
                    )

    # Module-level header chunk (docstring + imports + module constants summary)
    mod_doc = _first_doc_line(tree)
    header_end = min(len(lines), 45)
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            header_end = max(1, min(header_end, (node.lineno or 1) - 1))
            break
    header_text = "\n".join(lines[:header_end]).strip()
    if header_text:
        for sub_idx, (s_line, e_line, sub_text) in enumerate(
            split_with_overlap(header_text, 1, config.max_chunk_chars, config.chunk_overlap_chars)
        ):
            summary = f"Module {rel_path}" + (f" — {mod_doc}" if mod_doc else "")
            chunks.append(
                ChunkRecord(
                    chunk_id=make_id(rel_path, "module", str(sub_idx), str(s_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind="module",
                    symbol_name=Path(rel_path).stem,
                    start_line=s_line,
                    end_line=e_line,
                    summary=summary,
                    content=sub_text,
                    search_text=normalize_search_text(f"{rel_path}\n{summary}\n{sub_text}"),
                    is_test=is_test,
                )
            )

    def _emit_func(node: ast.FunctionDef | ast.AsyncFunctionDef, parent_cls: str | None = None) -> None:
        s_line = node.lineno
        e_line = node.end_lineno or s_line
        if node.decorator_list:
            dec_lines = [d.lineno for d in node.decorator_list if getattr(d, "lineno", None)]
            if dec_lines:
                s_line = min(s_line, min(dec_lines))
        qname = f"{parent_cls}.{node.name}" if parent_cls else node.name
        sig = _format_py_signature(node)
        doc = _first_doc_line(node)
        route = _extract_fastapi_route(node, router_prefixes)
        kind = "method" if parent_cls else "function"
        summary = f"{qname}: {sig}"
        if route:
            summary = f"Endpoint {route[0]} {route[1]} ({qname})"
            symbols.append(
                SymbolRecord(
                    symbol_id=make_id(rel_path, "endpoint", route[0], route[1], str(s_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind="endpoint",
                    name=f"{route[0]} {route[1]}",
                    qualified_name=f"{route[0]} {route[1]} -> {qname}",
                    signature=sig,
                    docstring=doc,
                    start_line=s_line,
                    end_line=e_line,
                    extra_json=json.dumps(
                        {"method": route[0], "path": route[1], "raw_path": route[1], "handler": qname},
                        ensure_ascii=False,
                    ),
                )
            )
        if doc:
            summary = f"{summary} — {doc}"
        symbols.append(
            SymbolRecord(
                symbol_id=make_id(rel_path, kind, qname, str(s_line)),
                rel_path=rel_path,
                subsystem=subsystem,
                kind=kind,
                name=node.name,
                qualified_name=qname,
                signature=sig,
                docstring=doc,
                start_line=s_line,
                end_line=e_line,
            )
        )
        body_text = "\n".join(lines[s_line - 1 : e_line])
        for sub_idx, (cs_line, ce_line, sub_text) in enumerate(
            split_with_overlap(body_text, s_line, config.max_chunk_chars, config.chunk_overlap_chars)
        ):
            chunks.append(
                ChunkRecord(
                    chunk_id=make_id(rel_path, kind, qname, str(sub_idx), str(cs_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind=kind,
                    symbol_name=qname,
                    start_line=cs_line,
                    end_line=ce_line,
                    summary=summary,
                    content=sub_text,
                    search_text=normalize_search_text(f"{rel_path}\n{summary}\n{sub_text}"),
                    is_test=is_test,
                )
            )
        for inner in ast.walk(node):
            if inner is node or not isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            inner_route = _extract_fastapi_route(inner, router_prefixes)
            if not inner_route:
                continue
            is_line = inner.lineno
            ie_line = inner.end_lineno or is_line
            if inner.decorator_list:
                dec_lines = [d.lineno for d in inner.decorator_list if getattr(d, "lineno", None)]
                if dec_lines:
                    is_line = min(is_line, min(dec_lines))
            inner_handler = f"{qname}.{inner.name}"
            symbols.append(
                SymbolRecord(
                    symbol_id=make_id(rel_path, "endpoint", inner_route[0], inner_route[1], str(is_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind="endpoint",
                    name=f"{inner_route[0]} {inner_route[1]}",
                    qualified_name=f"{inner_route[0]} {inner_route[1]} -> {inner_handler}",
                    signature=_format_py_signature(inner),
                    docstring=_first_doc_line(inner),
                    start_line=is_line,
                    end_line=ie_line,
                    extra_json=json.dumps(
                        {
                            "method": inner_route[0],
                            "path": inner_route[1],
                            "raw_path": inner_route[1],
                            "handler": inner_handler,
                        },
                        ensure_ascii=False,
                    ),
                )
            )

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _emit_func(node)
        elif isinstance(node, ast.ClassDef):
            s_line = node.lineno
            e_line = node.end_lineno or s_line
            if node.decorator_list:
                dec_lines = [d.lineno for d in node.decorator_list if getattr(d, "lineno", None)]
                if dec_lines:
                    s_line = min(s_line, min(dec_lines))
            bases = []
            for b in node.bases:
                try:
                    bases.append(ast.unparse(b))
                except Exception:
                    pass
            sig = f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
            doc = _first_doc_line(node)
            summary = f"{sig}" + (f" — {doc}" if doc else "")
            symbols.append(
                SymbolRecord(
                    symbol_id=make_id(rel_path, "class", node.name, str(s_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind="class",
                    name=node.name,
                    qualified_name=node.name,
                    signature=sig,
                    docstring=doc,
                    start_line=s_line,
                    end_line=e_line,
                )
            )
            cls_text = "\n".join(lines[s_line - 1 : e_line])
            methods = [m for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if len(cls_text) <= 1600 or not methods:
                for sub_idx, (cs_line, ce_line, sub_text) in enumerate(
                    split_with_overlap(cls_text, s_line, config.max_chunk_chars, config.chunk_overlap_chars)
                ):
                    chunks.append(
                        ChunkRecord(
                            chunk_id=make_id(rel_path, "class", node.name, str(sub_idx), str(cs_line)),
                            rel_path=rel_path,
                            subsystem=subsystem,
                            kind="class",
                            symbol_name=node.name,
                            start_line=cs_line,
                            end_line=ce_line,
                            summary=summary,
                            content=sub_text,
                            search_text=normalize_search_text(f"{rel_path}\n{summary}\n{sub_text}"),
                            is_test=is_test,
                        )
                    )
                for m in methods:
                    ms = m.lineno
                    me = m.end_lineno or ms
                    symbols.append(
                        SymbolRecord(
                            symbol_id=make_id(rel_path, "method", f"{node.name}.{m.name}", str(ms)),
                            rel_path=rel_path,
                            subsystem=subsystem,
                            kind="method",
                            name=m.name,
                            qualified_name=f"{node.name}.{m.name}",
                            signature=_format_py_signature(m),
                            docstring=_first_doc_line(m),
                            start_line=ms,
                            end_line=me,
                        )
                    )
            else:
                first_method_line = min(m.lineno for m in methods)
                cls_header_end = max(s_line, first_method_line - 1)
                cls_header = "\n".join(lines[s_line - 1 : cls_header_end])
                if cls_header.strip():
                    chunks.append(
                        ChunkRecord(
                            chunk_id=make_id(rel_path, "class_header", node.name, str(s_line)),
                            rel_path=rel_path,
                            subsystem=subsystem,
                            kind="class",
                            symbol_name=node.name,
                            start_line=s_line,
                            end_line=cls_header_end,
                            summary=summary,
                            content=cls_header,
                            search_text=normalize_search_text(f"{rel_path}\n{summary}\n{cls_header}"),
                            is_test=is_test,
                        )
                    )
                for m in methods:
                    _emit_func(m, parent_cls=node.name)

    if not chunks and text.strip():
        chunks = _window_chunks(
            rel_path, subsystem, text, is_test, "python_module", max_chars=config.max_chunk_chars
        )
    router_mounts = _extract_router_mounts_from_tree(tree, rel_path, import_aliases)
    return chunks, symbols, edges, router_mounts


def parse_python(
    rel_path: str,
    subsystem: str,
    text: str,
    is_test: bool,
    config: RagConfig,
) -> tuple[list[ChunkRecord], list[SymbolRecord], list[EdgeRecord]]:
    """Parse Python source via AST into chunks, symbols, and import edges."""
    chunks, symbols, edges, _ = _parse_python_full(rel_path, subsystem, text, is_test, config)
    return chunks, symbols, edges


def parse_typescript(
    rel_path: str,
    subsystem: str,
    text: str,
    is_test: bool,
    config: RagConfig,
) -> tuple[list[ChunkRecord], list[SymbolRecord], list[EdgeRecord]]:
    """Parse TypeScript/TSX/JS files into declarations, chunks, and import edges."""
    edges: list[EdgeRecord] = []
    seen_imports: set[str] = set()
    for match in _TS_IMPORT_RE.finditer(text):
        mod = match.group(1).strip()
        if mod and mod not in seen_imports:
            seen_imports.add(mod)
            edges.append(EdgeRecord(src_path=rel_path, dst_module=mod, dst_path=None))

    lines = text.splitlines()
    decl_starts: list[tuple[int, str, str]] = []
    for idx, line in enumerate(lines):
        m = _TS_DECL_RE.match(line)
        if m:
            decl_starts.append((idx, m.group(1), m.group(2)))

    chunks: list[ChunkRecord] = []
    symbols: list[SymbolRecord] = []

    if not decl_starts:
        return (
            _window_chunks(
                rel_path,
                subsystem,
                text,
                is_test,
                "ts_module",
                window_lines=60,
                overlap_lines=10,
                max_chars=config.max_chunk_chars,
            ),
            symbols,
            edges,
        )

    # Emit import/header block if before first declaration
    first_decl_line = decl_starts[0][0]
    if first_decl_line > 0:
        header_text = "\n".join(lines[:first_decl_line]).strip()
        if header_text:
            for sub_idx, (s_line, e_line, sub_text) in enumerate(
                split_with_overlap(header_text, 1, config.max_chunk_chars, config.chunk_overlap_chars)
            ):
                chunks.append(
                    ChunkRecord(
                        chunk_id=make_id(rel_path, "ts_header", str(sub_idx), str(s_line)),
                        rel_path=rel_path,
                        subsystem=subsystem,
                        kind="ts_module",
                        symbol_name=Path(rel_path).stem,
                        start_line=s_line,
                        end_line=e_line,
                        summary=f"Module imports {rel_path}",
                        content=sub_text,
                        search_text=normalize_search_text(f"{rel_path}\n{sub_text}"),
                        is_test=is_test,
                    )
                )

    for i, (start_idx, decl_kind, decl_name) in enumerate(decl_starts):
        end_idx = decl_starts[i + 1][0] if i + 1 < len(decl_starts) else len(lines)
        block = "\n".join(lines[start_idx:end_idx]).rstrip()
        s_line = start_idx + 1
        e_line = start_idx + len(block.splitlines())
        sig = lines[start_idx].strip()[:180]
        sym_kind = (
            "component"
            if decl_name[:1].isupper() and not decl_name.isupper() and decl_kind in ("function", "const")
            else decl_kind
        )
        symbols.append(
            SymbolRecord(
                symbol_id=make_id(rel_path, sym_kind, decl_name, str(s_line)),
                rel_path=rel_path,
                subsystem=subsystem,
                kind=sym_kind,
                name=decl_name,
                qualified_name=decl_name,
                signature=sig,
                docstring="",
                start_line=s_line,
                end_line=max(s_line, e_line),
            )
        )
        summary = f"{sym_kind} {decl_name} ({rel_path}:{s_line})"
        for sub_idx, (cs_line, ce_line, sub_text) in enumerate(
            split_with_overlap(block, s_line, config.max_chunk_chars, config.chunk_overlap_chars)
        ):
            chunks.append(
                ChunkRecord(
                    chunk_id=make_id(rel_path, sym_kind, decl_name, str(sub_idx), str(cs_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind=sym_kind,
                    symbol_name=decl_name,
                    start_line=cs_line,
                    end_line=ce_line,
                    summary=summary,
                    content=sub_text,
                    search_text=normalize_search_text(f"{rel_path}\n{summary}\n{sub_text}"),
                    is_test=is_test,
                )
            )

    return chunks, symbols, edges


def parse_markdown(
    rel_path: str,
    subsystem: str,
    text: str,
    is_test: bool,
    config: RagConfig,
) -> tuple[list[ChunkRecord], list[SymbolRecord], list[EdgeRecord]]:
    """Split Markdown by headings (#, ##, ###) ignoring fenced code blocks."""
    lines = text.splitlines()
    if not lines:
        return [], [], []

    sections: list[tuple[int, int, str, list[str]]] = []
    stack: list[tuple[int, str]] = []
    cur_start = 1
    cur_lines: list[str] = []
    cur_trail: list[str] = [Path(rel_path).stem]
    fence_char: str | None = None
    fence_len = 0

    for idx, line in enumerate(lines, start=1):
        stripped = line.lstrip()
        fence_match = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_match:
            marker = fence_match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and not stripped[len(marker) :].strip():
                fence_char = None
                fence_len = 0
            cur_lines.append(line)
            continue

        if fence_char is None:
            m = _MD_HEADING_RE.match(line)
            if m:
                if cur_lines and any(ln.strip() for ln in cur_lines):
                    sections.append((cur_start, idx - 1, cur_trail[-1], list(cur_lines)))
                level = len(m.group(1))
                title = m.group(2).strip()
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, title))
                cur_trail = [t for _, t in stack]
                cur_start = idx
                cur_lines = [line]
                continue

        cur_lines.append(line)

    if cur_lines and any(ln.strip() for ln in cur_lines):
        sections.append((cur_start, len(lines), cur_trail[-1], list(cur_lines)))

    chunks: list[ChunkRecord] = []
    symbols: list[SymbolRecord] = []
    for sec_idx, (s_line, e_line, heading, sec_lines) in enumerate(sections):
        sec_text = "\n".join(sec_lines).strip()
        if not sec_text:
            continue
        breadcrumb = f"{Path(rel_path).name} > {heading}"
        if heading != Path(rel_path).stem:
            symbols.append(
                SymbolRecord(
                    symbol_id=make_id(rel_path, "heading", heading, str(s_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind="heading",
                    name=heading,
                    qualified_name=breadcrumb,
                    signature=heading,
                    docstring="",
                    start_line=s_line,
                    end_line=e_line,
                )
            )
        for sub_idx, (cs_line, ce_line, sub_text) in enumerate(
            split_with_overlap(sec_text, s_line, config.max_chunk_chars, config.chunk_overlap_chars)
        ):
            chunks.append(
                ChunkRecord(
                    chunk_id=make_id(rel_path, "doc_section", str(sec_idx), str(sub_idx), str(cs_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind="doc_section",
                    symbol_name=heading,
                    start_line=cs_line,
                    end_line=ce_line,
                    summary=breadcrumb,
                    content=sub_text,
                    search_text=normalize_search_text(f"{rel_path}\n{breadcrumb}\n{sub_text}"),
                    is_test=is_test,
                )
            )
    return chunks, symbols, []


def parse_docx(
    rel_path: str,
    subsystem: str,
    abs_path: Path,
    is_test: bool,
    config: RagConfig,
) -> tuple[list[ChunkRecord], list[SymbolRecord], list[EdgeRecord]]:
    """Extract headings, paragraphs, and tables from .docx files using python-docx."""
    try:
        import docx  # type: ignore[import-untyped]
        from docx.oxml.table import CT_Tbl  # type: ignore[import-untyped]
        from docx.oxml.text.paragraph import CT_P  # type: ignore[import-untyped]
        from docx.table import Table  # type: ignore[import-untyped]
        from docx.text.paragraph import Paragraph  # type: ignore[import-untyped]
    except ImportError:
        print(
            f"[project_rag] python-docx not installed; skipping {rel_path}",
            file=sys.stderr,
        )
        return [], [], []

    try:
        document = docx.Document(str(abs_path))
    except Exception as exc:
        print(f"[project_rag] failed to read {rel_path}: {exc}", file=sys.stderr)
        return [], [], []

    sections: list[tuple[str, list[str]]] = []
    cur_heading = Path(rel_path).stem
    cur_lines: list[str] = []

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, document)
            text = para.text.strip()
            if not text:
                continue
            style_name = (para.style.name if para.style else "") or ""
            if style_name.lower().startswith("heading"):
                if cur_lines:
                    sections.append((cur_heading, cur_lines))
                    cur_lines = []
                cur_heading = text
            cur_lines.append(text)
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, document)
            for row in tbl.rows:
                cells = [" ".join(c.text.split()) for c in row.cells]
                if any(cells):
                    cur_lines.append("| " + " | ".join(cells) + " |")

    if cur_lines:
        sections.append((cur_heading, cur_lines))

    chunks: list[ChunkRecord] = []
    symbols: list[SymbolRecord] = []
    para_cursor = 1
    for sec_idx, (heading, sec_lines) in enumerate(sections):
        sec_text = "\n".join(sec_lines)
        start_p = para_cursor
        end_p = para_cursor + len(sec_lines) - 1
        para_cursor = end_p + 1
        breadcrumb = f"{Path(rel_path).name} > {heading}"
        symbols.append(
            SymbolRecord(
                symbol_id=make_id(rel_path, "docx_heading", heading, str(start_p)),
                rel_path=rel_path,
                subsystem=subsystem,
                kind="heading",
                name=heading,
                qualified_name=breadcrumb,
                signature=heading,
                docstring="",
                start_line=start_p,
                end_line=end_p,
            )
        )
        for sub_idx, (cs_line, ce_line, sub_text) in enumerate(
            split_with_overlap(sec_text, start_p, config.max_chunk_chars, config.chunk_overlap_chars)
        ):
            chunks.append(
                ChunkRecord(
                    chunk_id=make_id(rel_path, "docx_section", str(sec_idx), str(sub_idx), str(cs_line)),
                    rel_path=rel_path,
                    subsystem=subsystem,
                    kind="docx_section",
                    symbol_name=heading,
                    start_line=cs_line,
                    end_line=ce_line,
                    summary=breadcrumb,
                    content=sub_text,
                    search_text=normalize_search_text(f"{rel_path}\n{breadcrumb}\n{sub_text}"),
                    is_test=is_test,
                )
            )
    return chunks, symbols, []


def chunk_file_with_mounts(
    root_dir: Path,
    rel_path: str,
    config: RagConfig,
) -> tuple[list[ChunkRecord], list[SymbolRecord], list[EdgeRecord], list[RouterMountRecord]]:
    """Dispatch a workspace file to the appropriate parser/chunker, including FastAPI mounts."""
    abs_path = root_dir / rel_path
    subsystem = classify_subsystem(rel_path)
    is_test = is_test_path(rel_path)
    ext = abs_path.suffix.lower()

    if ext == ".docx":
        chunks, syms, edges = parse_docx(rel_path, subsystem, abs_path, is_test, config)
        return chunks, syms, edges, []

    try:
        text = abs_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = abs_path.read_text(encoding="utf-8", errors="replace")

    if not text.strip():
        return [], [], [], []

    if ext == ".py":
        return _parse_python_full(rel_path, subsystem, text, is_test, config)
    if ext in (".ts", ".tsx", ".js", ".jsx"):
        chunks, syms, edges = parse_typescript(rel_path, subsystem, text, is_test, config)
        return chunks, syms, edges, []
    if ext == ".md":
        chunks, syms, edges = parse_markdown(rel_path, subsystem, text, is_test, config)
        return chunks, syms, edges, []

    return (
        _window_chunks(
            rel_path,
            subsystem,
            text,
            is_test,
            "config_or_text",
            window_lines=70,
            overlap_lines=10,
            max_chars=config.max_chunk_chars,
        ),
        [],
        [],
        [],
    )


def chunk_file(
    root_dir: Path,
    rel_path: str,
    config: RagConfig,
) -> tuple[list[ChunkRecord], list[SymbolRecord], list[EdgeRecord]]:
    """Dispatch a workspace file to the appropriate parser/chunker."""
    chunks, syms, edges, _ = chunk_file_with_mounts(root_dir, rel_path, config)
    return chunks, syms, edges
