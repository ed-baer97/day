"""Zero-dependency JSON-RPC 2.0 MCP stdio server for LPG Project RAG."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, BinaryIO

# Ensure logs/progress bars from third-party libraries never pollute stdout JSON-RPC framing.
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("PYTHONUTF8", "1")

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.project_rag import __version__  # noqa: E402
from tools.project_rag.config import RagConfig  # noqa: E402
from tools.project_rag.engine import RagEngine  # noqa: E402

_SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "rag_search",
        "description": (
            "Hybrid semantic + BM25 search across the LPG Digital Trail codebase, "
            "Markdown docs, ADRs, and .docx specs. Supports Russian and English queries."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language question or code query."},
                "subsystem": {
                    "type": "string",
                    "description": "Optional subsystem filter: backend, frontend, station-edge, deploy, hardware, adr, docs, root.",
                },
                "kinds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional chunk kind filter (e.g. function, method, class, component, doc_section).",
                },
                "code_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Search only source code chunks (functions, classes, methods, components).",
                },
                "docs_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Search only Markdown and .docx documentation chunks.",
                },
                "max_per_file": {
                    "type": "integer",
                    "default": 2,
                    "minimum": 1,
                    "maximum": 10,
                    "description": "Maximum number of chunks returned from a single file.",
                },
                "top_k": {"type": "integer", "default": 8, "minimum": 1, "maximum": 25},
                "include_tests": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "rag_symbol",
        "description": (
            "Find exact symbol definitions (classes, functions, FastAPI endpoints, CLI commands, TS components) "
            "together with import/imported_by relationships."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Symbol name, route path, or substring."},
                "subsystem": {"type": "string", "description": "Optional subsystem filter."},
                "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 30},
            },
            "required": ["name"],
        },
    },
    {
        "name": "rag_map",
        "description": (
            "Return a live architectural map of the repository: subsystems, core modules by fan-in, "
            "FastAPI endpoints, CLI commands, frontend pages, and ADRs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "subsystem": {"type": "string", "description": "Optional subsystem filter."},
            },
        },
    },
    {
        "name": "rag_related",
        "description": (
            "Given a workspace-relative file path, return its outgoing imports, reverse importers (imported_by), "
            "defined symbols, and semantically related docs/ADRs/files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "rel_path": {"type": "string", "description": "Workspace-relative POSIX path."},
                "top_k": {"type": "integer", "default": 6, "minimum": 1, "maximum": 20},
            },
            "required": ["rel_path"],
        },
    },
    {
        "name": "rag_status",
        "description": "Check RAG index health, file/chunk/symbol counts, active embedding model, and stale files.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "rag_reindex",
        "description": "Incrementally (or forcibly) rebuild the local RAG index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {"type": "boolean", "default": False},
            },
        },
    },
]


_MAX_MESSAGE_BYTES = 10_000_000


def _read_message(stream: BinaryIO) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message (supports both newline-delimited JSON and Content-Length)."""
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None, False
        stripped = raw_line.strip()
        if not stripped:
            continue
        if not stripped.startswith(b"{"):
            headers: dict[str, str] = {}
            line = stripped
            while line:
                if b":" in line:
                    k, v = line.decode("ascii", errors="replace").split(":", 1)
                    headers[k.strip().lower()] = v.strip()
                next_line = stream.readline()
                if not next_line:
                    return None, True
                line = next_line.strip()
            raw_len = headers.get("content-length", "")
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError(f"Invalid Content-Length header: {raw_len!r}") from exc
            if length <= 0 or length > _MAX_MESSAGE_BYTES:
                raise ValueError(f"Content-Length out of range: {length}")
            chunks: list[bytes] = []
            remaining = length
            while remaining > 0:
                chunk = stream.read(remaining)
                if not chunk:
                    return None, True
                chunks.append(chunk)
                remaining -= len(chunk)
            body = b"".join(chunks)
            return json.loads(body.decode("utf-8")), True
        return json.loads(stripped.decode("utf-8")), False


def _write_message(stream: BinaryIO, payload: dict[str, Any], framed: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def _format_tool_result(name: str, data: dict[str, Any]) -> str:
    if name == "rag_search":
        lines = [f"Found {data['count']} results (model: {data['model_id']}):"]
        for i, r in enumerate(data["results"], start=1):
            sym = f" | {r['symbol_name']}" if r["symbol_name"] else ""
            lines.append(
                f"\n### {i}. `{r['rel_path']}:{r['start_line']}-{r['end_line']}`{sym} ({r['subsystem']}, score={r['score']})\n"
                f"**Summary:** {r['summary']}\n```\n{r['snippet']}\n```"
            )
        return "\n".join(lines)
    return json.dumps(data, ensure_ascii=False, indent=2)


class McpServer:
    """Handles MCP JSON-RPC 2.0 requests against a RagEngine instance."""

    def __init__(self, engine: RagEngine) -> None:
        self.engine = engine

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no id and require no response
        if req_id is None:
            return None

        try:
            if method == "initialize":
                client_proto = params.get("protocolVersion")
                proto = (
                    client_proto
                    if client_proto in _SUPPORTED_PROTOCOL_VERSIONS
                    else _SUPPORTED_PROTOCOL_VERSIONS[0]
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": proto,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "lpg-project-rag", "version": __version__},
                    },
                }

            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _TOOLS}}

            if method == "tools/call":
                tool_name = params.get("name", "")
                args = params.get("arguments") or {}
                try:
                    data = self._call_tool(tool_name, args)
                    text = _format_tool_result(tool_name, data)
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": text}],
                            "isError": False,
                        },
                    }
                except Exception as exc:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Error in {tool_name}: {exc}"}],
                            "isError": True,
                        },
                    }

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "rag_search":
            raw_kinds = args.get("kinds")
            parsed_kinds = [str(k) for k in raw_kinds] if isinstance(raw_kinds, list) and raw_kinds else None
            return self.engine.search(
                query=str(args["query"]),
                subsystem=args.get("subsystem"),
                kinds=parsed_kinds,
                include_tests=bool(args.get("include_tests", False)),
                code_only=bool(args.get("code_only", False)),
                docs_only=bool(args.get("docs_only", False)),
                max_per_file=int(args.get("max_per_file", 2)),
                top_k=int(args.get("top_k", 8)),
                refresh_embeddings=False,
            )
        if name == "rag_symbol":
            return self.engine.find_symbol(
                name=str(args["name"]),
                subsystem=args.get("subsystem"),
                limit=int(args.get("limit", 10)),
                refresh_embeddings=False,
            )
        if name == "rag_map":
            return self.engine.repo_map(
                subsystem=args.get("subsystem"),
                refresh_embeddings=False,
            )
        if name == "rag_related":
            return self.engine.related_files(
                rel_path=str(args["rel_path"]),
                top_k=int(args.get("top_k", 6)),
                refresh_embeddings=False,
            )
        if name == "rag_status":
            return self.engine.status()
        if name == "rag_reindex":
            return self.engine.index(force=bool(args.get("force", False)))
        raise ValueError(f"Unknown tool: {name}")


def run_mcp_server(root_dir: Path | None = None) -> None:
    """Run the stdio MCP loop, reserving raw stdout exclusively for JSON-RPC."""
    raw_in = sys.stdin.buffer
    orig_fd = os.dup(1)
    os.dup2(2, 1)
    raw_out = os.fdopen(orig_fd, "wb", buffering=0)
    # Redirect Python sys.stdout to sys.stderr so stray prints never break JSON-RPC
    sys.stdout = sys.stderr
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    config = RagConfig.from_env(root_dir=root_dir)
    engine = RagEngine(config=config)
    server = McpServer(engine)

    try:
        while True:
            try:
                req, framed = _read_message(raw_in)
            except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
                print(f"[project_rag.mcp] malformed input: {exc}", file=sys.stderr)
                _write_message(
                    raw_out,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                    framed=True,
                )
                continue
            except Exception as exc:
                print(f"[project_rag.mcp] stream error: {exc}", file=sys.stderr)
                break
            if req is None:
                break
            resp = server.handle_request(req)
            if resp is not None:
                _write_message(raw_out, resp, framed=framed)
    finally:
        raw_out.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="LPG Project RAG MCP stdio server")
    parser.add_argument("--root", type=Path, default=None, help="Repository root directory")
    parsed, _unknown = parser.parse_known_args()
    run_mcp_server(root_dir=parsed.root)
