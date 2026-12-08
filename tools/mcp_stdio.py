"""Shared zero-dependency JSON-RPC 2.0 stdio transport for local MCP servers."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Iterator
from typing import Any, BinaryIO, Callable

MAX_MESSAGE_BYTES = 10_000_000
_MAX_HEADER_LINES = 32
_MAX_HEADER_LINE_BYTES = 8192


class MalformedMessageError(ValueError):
    """Raised when an incoming JSON-RPC frame cannot be parsed."""

    def __init__(self, message: str, *, framed: bool) -> None:
        super().__init__(message)
        self.framed = framed


def _readline_bounded(stream: BinaryIO, limit: int) -> bytes:
    try:
        return stream.readline(limit)
    except TypeError:
        return stream.readline()


def read_message(
    stream: BinaryIO,
    *,
    max_bytes: int = MAX_MESSAGE_BYTES,
) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message supporting both Content-Length framing and NDJSON."""
    while True:
        raw_line = _readline_bounded(stream, max_bytes + 1)
        if not raw_line:
            return None, False
        if len(raw_line) > max_bytes:
            raise MalformedMessageError(
                f"Input line exceeds limit ({max_bytes} bytes)",
                framed=not raw_line.lstrip().startswith(b"{"),
            )
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith((b"{", b"[")):
            try:
                return json.loads(stripped.decode("utf-8")), False
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise MalformedMessageError(str(exc), framed=False) from exc

        headers: dict[str, str] = {}
        line = stripped
        header_count = 0
        while line:
            header_count += 1
            if header_count > _MAX_HEADER_LINES or len(line) > _MAX_HEADER_LINE_BYTES:
                raise MalformedMessageError("Too many or oversized MCP headers", framed=True)
            if b":" in line:
                k, v = line.decode("ascii", errors="replace").split(":", 1)
                headers[k.strip().lower()] = v.strip()
            next_line = _readline_bounded(stream, _MAX_HEADER_LINE_BYTES + 1)
            if not next_line:
                return None, True
            if len(next_line) > _MAX_HEADER_LINE_BYTES:
                raise MalformedMessageError("Oversized MCP header line", framed=True)
            line = next_line.strip()

        raw_len = headers.get("content-length", "")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise MalformedMessageError(
                f"Invalid Content-Length header: {raw_len!r}", framed=True
            ) from exc
        if length <= 0 or length > max_bytes:
            raise MalformedMessageError(f"Content-Length out of range: {length}", framed=True)

        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = stream.read(remaining)
            if not chunk:
                return None, True
            chunks.append(chunk)
            remaining -= len(chunk)
        try:
            return json.loads(b"".join(chunks).decode("utf-8")), True
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise MalformedMessageError(str(exc), framed=True) from exc


def write_message(stream: BinaryIO, payload: dict[str, Any], *, framed: bool) -> None:
    """Write one JSON-RPC message using either Content-Length framing or NDJSON."""
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


@contextlib.contextmanager
def reserve_stdio_stdout() -> Iterator[BinaryIO]:
    """Reserve OS stdout fd 1 exclusively for JSON-RPC and redirect all stray prints to stderr."""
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
    try:
        yield raw_out
    finally:
        try:
            os.dup2(raw_out.fileno(), 1)
        except OSError:
            pass
        sys.stdout = orig_stdout
        raw_out.close()


def run_stdio_loop(
    handle_request: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    log_tag: str,
    raw_out: BinaryIO | None = None,
) -> None:
    """Run the JSON-RPC stdio loop using an already-reserved raw_out or reserving stdout itself."""
    raw_in = sys.stdin.buffer
    last_framed = False

    def _pump(out_stream: BinaryIO) -> None:
        nonlocal last_framed
        while True:
            try:
                req, framed = read_message(raw_in)
            except MalformedMessageError as exc:
                print(f"[{log_tag}] malformed input: {exc}", file=sys.stderr)
                write_message(
                    out_stream,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                    framed=exc.framed,
                )
                continue
            except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
                print(f"[{log_tag}] malformed input: {exc}", file=sys.stderr)
                write_message(
                    out_stream,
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
                write_message(out_stream, resp, framed=framed)

    if raw_out is not None:
        _pump(raw_out)
    else:
        with reserve_stdio_stdout() as reserved_out:
            _pump(reserved_out)
