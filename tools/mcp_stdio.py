"""Shared zero-dependency JSON-RPC 2.0 stdio transport for local MCP servers."""

from __future__ import annotations

import json
import os
import sys
from typing import Any, BinaryIO, Callable

MAX_MESSAGE_BYTES = 10_000_000


def read_message(
    stream: BinaryIO,
    *,
    max_bytes: int = MAX_MESSAGE_BYTES,
) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message supporting both Content-Length framing and NDJSON."""
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None, False
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith(b"{"):
            if len(stripped) > max_bytes:
                raise ValueError(f"NDJSON message exceeds limit: {len(stripped)}")
            return json.loads(stripped.decode("utf-8")), False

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
        if length <= 0 or length > max_bytes:
            raise ValueError(f"Content-Length out of range: {length}")

        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = stream.read(remaining)
            if not chunk:
                return None, True
            chunks.append(chunk)
            remaining -= len(chunk)
        return json.loads(b"".join(chunks).decode("utf-8")), True


def write_message(stream: BinaryIO, payload: dict[str, Any], *, framed: bool) -> None:
    """Write one JSON-RPC message using either Content-Length framing or NDJSON."""
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def run_stdio_loop(
    handle_request: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    log_tag: str,
) -> None:
    """Reserve OS stdout fd 1 exclusively for JSON-RPC, redirecting stray prints to stderr."""
    raw_in = sys.stdin.buffer
    orig_stdout = sys.stdout
    orig_fd = os.dup(1)
    os.dup2(2, 1)
    raw_out = os.fdopen(orig_fd, "wb", buffering=0)
    sys.stdout = sys.stderr
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    last_framed = False
    try:
        while True:
            try:
                req, framed = read_message(raw_in)
            except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
                print(f"[{log_tag}] malformed input: {exc}", file=sys.stderr)
                write_message(
                    raw_out,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                    framed=last_framed,
                )
                continue
            except Exception as exc:
                print(f"[{log_tag}] stream error: {exc}", file=sys.stderr)
                break
            if req is None:
                break
            last_framed = framed
            resp = handle_request(req)
            if resp is not None:
                write_message(raw_out, resp, framed=framed)
    finally:
        try:
            os.dup2(raw_out.fileno(), 1)
        except OSError:
            pass
        sys.stdout = orig_stdout
        raw_out.close()
