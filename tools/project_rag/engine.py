"""Core indexing, incremental refresh, hybrid RRF search, and graph lookup engine."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from tools.project_rag.chunkers import ChunkRecord, chunk_file_with_mounts
from tools.project_rag.config import (
    IGNORE_DIRS,
    RagConfig,
    classify_subsystem,
    detect_language,
    is_supported_file,
    is_test_path,
)
from tools.project_rag.embeddings import EmbeddingProvider, create_embedder
from tools.project_rag.graph import build_live_map, resolve_edge_targets, resolve_endpoint_prefixes
from tools.project_rag.store import FileMeta, RagStore

_TEST_QUERY_RE = re.compile(r"\b(tests?|pytest|unit|spec|тест\w*)\b", re.IGNORECASE)
_QUERY_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
_PASSAGE_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])|([A-Z]+)([A-Z][a-z])")

CODE_KINDS: tuple[str, ...] = (
    "module",
    "class",
    "function",
    "method",
    "component",
    "interface",
    "type",
    "const",
    "enum",
    "ts_module",
    "python_module",
    "python_fallback",
)
DOC_KINDS: tuple[str, ...] = ("doc_section", "docx_section")


@contextmanager
def _index_lock(lock_path: Path, timeout_sec: float = 30.0) -> Iterator[None]:
    """Acquire an advisory cross-process lock to serialize index writes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as fh:
        deadline = time.monotonic() + timeout_sec
        if os.name == "nt":
            import msvcrt

            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if timeout_sec <= 0 or time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for RAG index lock: {lock_path}") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl  # type: ignore[import-not-found]

            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if timeout_sec <= 0 or time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for RAG index lock: {lock_path}") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _split_identifier(name: str) -> str:
    if not name or ("_" not in name and not any(c.isupper() for c in name[1:])):
        return ""
    expanded = _PASSAGE_CAMEL_RE.sub(
        lambda m: f"{m.group(1) or m.group(3)} {m.group(2) or m.group(4)}",
        name,
    )
    return expanded.replace("_", " ").strip().lower()


def _passage_text(c: ChunkRecord | dict) -> str:
    if isinstance(c, dict):
        summary = c.get("summary", "")
        rel_path = c.get("rel_path", "")
        content = c.get("content", "")
        symbol_name = c.get("symbol_name", "")
        kind = c.get("kind", "")
    else:
        summary = c.summary
        rel_path = c.rel_path
        content = c.content
        symbol_name = c.symbol_name
        kind = c.kind
    words = _split_identifier(symbol_name) if kind in CODE_KINDS else ""
    header = "\n".join(part for part in (summary, words, rel_path) if part)
    return f"{header}\n{content}"[:2400]


def _trim_snippet(text: str, max_chars: int = 900) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    last_nl = cut.rfind("\n")
    if last_nl > max_chars // 2:
        cut = cut[:last_nl]
    return cut.rstrip() + "\n... [truncated]"


class RagEngine:
    """High-level orchestrator for indexing and querying a project repository."""

    def __init__(
        self,
        config: RagConfig | None = None,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self.config = config or RagConfig.from_env()
        self.store = RagStore(self.config.db_path)
        self.embedder = embedder or create_embedder(self.config)
        self._lock = threading.RLock()
        # model_id, last_indexed_at, chunk ids, paths, subsystems, kinds, is_test, matrix
        self._vec_cache: tuple[
            str,
            str,
            list[str],
            list[str],
            list[str],
            list[str],
            np.ndarray,
            np.ndarray,
        ] | None = None

    def scan_workspace(self) -> dict[str, tuple[float, int]]:
        """Walk root_dir and return supported files mapped to (mtime, size_bytes)."""
        found: dict[str, tuple[float, int]] = {}
        root = self.config.root_dir
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS)
            cur_dir = Path(dirpath)
            for fname in sorted(filenames):
                abs_path = cur_dir / fname
                if abs_path.is_symlink():
                    continue
                try:
                    resolved = abs_path.resolve()
                    if not resolved.is_relative_to(root):
                        continue
                    rel_path = abs_path.relative_to(root).as_posix()
                except (OSError, ValueError):
                    continue
                if not is_supported_file(rel_path):
                    continue
                try:
                    st = abs_path.stat()
                except OSError:
                    continue
                if st.st_size > self.config.max_file_bytes:
                    continue
                found[rel_path] = (float(st.st_mtime), int(st.st_size))
        return found

    def _stale_summary(
        self,
        scanned: dict[str, tuple[float, int]],
        db_files: dict[str, FileMeta],
    ) -> tuple[list[str], list[str]]:
        deleted = [p for p in db_files if p not in scanned]
        changed: list[str] = []
        for rel_path, (mtime, size_bytes) in scanned.items():
            prev = db_files.get(rel_path)
            if prev is None:
                changed.append(rel_path)
            elif abs(prev.mtime - mtime) > 1e-4 or prev.size_bytes != size_bytes:
                changed.append(rel_path)
        return changed, deleted

    def index(
        self,
        force: bool = False,
        *,
        reembed_stale: bool = True,
        skip_if_locked: bool = False,
        embed: bool = True,
    ) -> dict:
        """Incrementally (or fully with force=True) index the workspace.

        ``embed=False`` updates chunks, FTS and the import graph without calling the
        embedding model. Query paths use that so an MCP request is not blocked on
        passage embedding; ``index()`` / ``rag_reindex`` still compute vectors.
        """
        if not embed:
            reembed_stale = False
        t0 = time.perf_counter()
        lock_path = self.config.db_path.with_suffix(".lock")
        lock_timeout = 0.0 if skip_if_locked else 30.0
        try:
            lock_ctx = _index_lock(lock_path, timeout_sec=lock_timeout)
            lock_ctx.__enter__()
        except TimeoutError:
            if skip_if_locked:
                return {
                    "skipped_locked": True,
                    "indexed": 0,
                    "skipped": 0,
                    "deleted": 0,
                    "reembedded": 0,
                    "model_id": self.embedder.model_id,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
            raise

        try:
            with self._lock:
                scanned = self.scan_workspace()
                db_files = self.store.get_files_map()
                prev_model = self.store.get_meta("embedding_model")
                now_iso = datetime.now(timezone.utc).isoformat(timespec="microseconds")

                deleted = [p for p in db_files if p not in scanned]
                indexed_count = 0
                skipped_count = 0
                reembedded_count = 0
                mtime_updates: list[tuple[str, float, int]] = []
                files_to_index: list[tuple[str, float, int, str]] = []

                for rel_path, (mtime, size_bytes) in scanned.items():
                    prev = db_files.get(rel_path)
                    if not force and prev is not None:
                        if abs(prev.mtime - mtime) <= 1e-4 and prev.size_bytes == size_bytes:
                            skipped_count += 1
                            continue

                    abs_path = self.config.root_dir / rel_path
                    try:
                        sha = _sha256_file(abs_path)
                    except OSError:
                        continue

                    if not force and prev is not None and prev.sha256 == sha:
                        mtime_updates.append((rel_path, mtime, size_bytes))
                        skipped_count += 1
                        continue

                    files_to_index.append((rel_path, mtime, size_bytes, sha))

                if deleted or mtime_updates:
                    with self.store.session() as conn:
                        if deleted:
                            self.store.delete_files(deleted, conn=conn)
                        for rel_path, mtime, size_bytes in mtime_updates:
                            self.store.update_file_mtime(rel_path, mtime, size_bytes, conn=conn)

                batch_files: list[tuple[FileMeta, list[ChunkRecord], list, list, list]] = []
                batch_chunks: list[ChunkRecord] = []

                def _flush_batch() -> None:
                    nonlocal indexed_count
                    if not batch_files:
                        return
                    write_embeddings = embed and bool(batch_chunks)
                    if write_embeddings:
                        passages = [_passage_text(c) for c in batch_chunks]
                        all_embeddings = self.embedder.embed_passages(passages)
                    else:
                        all_embeddings = np.zeros((0, 0), dtype=np.float32)

                    offset = 0
                    with self.store.session() as conn:
                        for fmeta, fchunks, fsyms, fedges, fmounts in batch_files:
                            count = len(fchunks)
                            file_write = write_embeddings and count > 0
                            if file_write:
                                f_emb = all_embeddings[offset : offset + count]
                                offset += count
                            else:
                                f_emb = np.zeros((0, 0), dtype=np.float32)
                            self.store.replace_file_data(
                                file_meta=fmeta,
                                chunks=fchunks,
                                symbols=fsyms,
                                edges=fedges,
                                embeddings=f_emb,
                                model_id=self.embedder.model_id,
                                conn=conn,
                                router_mounts=fmounts,
                                write_embeddings=file_write,
                            )
                            indexed_count += 1
                    batch_files.clear()
                    batch_chunks.clear()

                for rel_path, mtime, size_bytes, sha in files_to_index:
                    try:
                        chunks, symbols, edges, mounts = chunk_file_with_mounts(
                            self.config.root_dir, rel_path, self.config
                        )
                    except OSError:
                        continue
                    file_meta = FileMeta(
                        rel_path=rel_path,
                        sha256=sha,
                        mtime=mtime,
                        size_bytes=size_bytes,
                        subsystem=classify_subsystem(rel_path),
                        language=detect_language(rel_path),
                        is_test=is_test_path(rel_path),
                        indexed_at=now_iso,
                    )
                    batch_files.append((file_meta, chunks, symbols, edges, mounts))
                    batch_chunks.extend(chunks)
                    if len(batch_chunks) >= 64 or len(batch_files) >= 20:
                        _flush_batch()
                _flush_batch()

                # A degraded embedder (ONNX model failed to load) must never overwrite or prune
                # the real model's vectors: index text/FTS/symbols only and keep stored embeddings.
                degraded = self._embedder_degraded()
                if reembed_stale and not degraded:
                    stale_chunks = self.store.load_chunks_needing_embedding(self.embedder.model_id)
                    if stale_chunks:
                        for pos in range(0, len(stale_chunks), 256):
                            chunk_batch = stale_chunks[pos : pos + 256]
                            chunk_ids = [c["chunk_id"] for c in chunk_batch]
                            passages = [_passage_text(c) for c in chunk_batch]
                            embeddings = self.embedder.embed_passages(passages)
                            self.store.upsert_embeddings(
                                chunk_ids=chunk_ids,
                                embeddings=embeddings,
                                model_id=self.embedder.model_id,
                                prune_other_models=False,
                            )
                        self.store.prune_stale_embeddings(self.embedder.model_id)
                        reembedded_count = len(stale_chunks)

                if indexed_count > 0 or deleted or force or prev_model is None:
                    resolve_edge_targets(self.store)
                    resolve_endpoint_prefixes(self.store)

                with self.store.session() as conn:
                    if embed and (reembed_stale or prev_model is None) and not degraded:
                        self.store.set_meta("embedding_model", self.embedder.model_id, conn=conn)
                    self.store.set_meta("last_indexed_at", now_iso, conn=conn)
                self._vec_cache = None

                stats = self.store.get_stats()
        finally:
            lock_ctx.__exit__(None, None, None)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        result = {
            "indexed": indexed_count,
            "skipped": skipped_count,
            "deleted": len(deleted),
            "reembedded": reembedded_count,
            "total_files": stats["files"],
            "total_chunks": stats["chunks"],
            "total_symbols": stats["symbols"],
            "total_edges": stats["edges"],
            "model_id": self.embedder.model_id,
            "elapsed_ms": elapsed_ms,
        }
        if degraded:
            result["degraded_embedder"] = True
        return result

    def _embedder_degraded(self) -> bool:
        return bool(getattr(self.embedder, "is_fallback", False))

    def ensure_fresh(self, *, check_model: bool = True, embed: bool = True) -> dict | None:
        """Check mtimes/sizes and incrementally re-index only if changes are detected.

        A model switch is never migrated implicitly: two processes configured with different
        models (e.g. a stale MCP server and the CLI) would otherwise re-embed the whole index
        back and forth. Migration happens only via an explicit ``index()`` / ``rag_reindex``.

        ``embed=False`` refreshes text, symbols and edges without passage embeddings.
        MCP query tools use that so a request does not wait on the ONNX model.
        """
        scanned = self.scan_workspace()
        db_files = self.store.get_files_map()
        changed, deleted = self._stale_summary(scanned, db_files)
        prev_model = self.store.get_meta("embedding_model")
        same_model = (
            prev_model in (None, self.embedder.model_id) and not self._embedder_degraded()
        )
        # Chunks embedded while the model was unavailable (hash fallback) get repaired here.
        needs_repair = (
            check_model
            and embed
            and same_model
            and prev_model is not None
            and self.store.count_chunks_needing_embedding(self.embedder.model_id) > 0
        )
        if changed or deleted or needs_repair:
            return self.index(
                force=False,
                reembed_stale=embed and check_model and same_model,
                skip_if_locked=True,
                embed=embed,
            )
        return None

    def _index_token(self) -> str:
        return self.store.get_meta("last_indexed_at") or ""

    def _get_vector_cache(
        self,
    ) -> tuple[list[str], list[str], list[str], list[str], np.ndarray, np.ndarray]:
        with self._lock:
            token = self._index_token()
            if (
                self._vec_cache is not None
                and self._vec_cache[0] == self.embedder.model_id
                and self._vec_cache[1] == token
            ):
                return (
                    self._vec_cache[2],
                    self._vec_cache[3],
                    self._vec_cache[4],
                    self._vec_cache[5],
                    self._vec_cache[6],
                    self._vec_cache[7],
                )
            chunk_ids, rel_paths, subsystems, kinds, is_tests, mat = (
                self.store.load_embeddings_with_meta(self.embedder.model_id)
            )
            token_after = self._index_token()
            if token_after == token:
                self._vec_cache = (
                    self.embedder.model_id,
                    token,
                    chunk_ids,
                    rel_paths,
                    subsystems,
                    kinds,
                    is_tests,
                    mat,
                )
            else:
                self._vec_cache = None
            return chunk_ids, rel_paths, subsystems, kinds, is_tests, mat

    def search(
        self,
        query: str,
        subsystem: str | None = None,
        kinds: list[str] | None = None,
        include_tests: bool = False,
        code_only: bool = False,
        docs_only: bool = False,
        max_per_file: int = 2,
        top_k: int = 8,
        auto_refresh: bool = True,
        refresh_embeddings: bool = True,
    ) -> dict:
        """Run hybrid BM25 + semantic vector search with RRF and symbol/path boost."""
        if auto_refresh:
            self.ensure_fresh(embed=refresh_embeddings)

        effective_tests = include_tests or bool(_TEST_QUERY_RE.search(query))
        effective_max_per_file = max(1, int(max_per_file))
        effective_kinds: list[str] | None = kinds
        if effective_kinds is None:
            if code_only and not docs_only:
                effective_kinds = list(CODE_KINDS)
            elif docs_only and not code_only:
                effective_kinds = list(DOC_KINDS)

        pool_k = max(40, top_k * 6)

        fts_rows = self.store.fts_search(
            query=query,
            subsystem=subsystem,
            kinds=effective_kinds,
            include_tests=effective_tests,
            limit=pool_k,
        )

        vec_ranks: list[tuple[str, float]] = []
        chunk_ids, _rel_paths, subsystems, chunk_kinds, is_tests, mat = self._get_vector_cache()
        if chunk_ids and mat.size > 0:
            with self._lock:
                qvec = self.embedder.embed_query(query)
            if qvec.shape[0] == mat.shape[1]:
                mask = np.ones(len(chunk_ids), dtype=bool)
                if not effective_tests:
                    mask &= ~is_tests
                if subsystem:
                    mask &= np.asarray([s == subsystem for s in subsystems], dtype=bool)
                if effective_kinds:
                    kind_set = set(effective_kinds)
                    mask &= np.asarray([k in kind_set for k in chunk_kinds], dtype=bool)
                valid_idx = np.flatnonzero(mask)
                if valid_idx.size > 0:
                    sims = mat[valid_idx] @ qvec
                    top_n = min(int(valid_idx.size), pool_k)
                    if top_n == int(valid_idx.size):
                        order = np.argsort(-sims)
                    else:
                        part = np.argpartition(-sims, top_n - 1)[:top_n]
                        order = part[np.argsort(-sims[part])]
                    for pos in order:
                        vec_ranks.append(
                            (chunk_ids[int(valid_idx[int(pos)])], float(sims[int(pos)]))
                        )

        # Reciprocal Rank Fusion
        rrf_k = 60.0
        w_fts = 1.0
        w_vec = 1.4 if self.embedder.is_semantic else 0.45

        scores: dict[str, float] = {}
        chunks_by_id: dict[str, dict] = {}

        for rank, row in enumerate(fts_rows, start=1):
            cid = row["chunk_id"]
            chunks_by_id[cid] = row
            scores[cid] = scores.get(cid, 0.0) + w_fts / (rrf_k + rank)

        missing_ids = [cid for cid, _ in vec_ranks if cid not in chunks_by_id]
        if missing_ids:
            chunks_by_id.update(
                self.store.get_chunks_by_ids(
                    missing_ids,
                    subsystem=subsystem,
                    kinds=effective_kinds,
                    include_tests=effective_tests,
                )
            )

        vec_sim_map: dict[str, float] = {}
        for rank, (cid, sim) in enumerate(vec_ranks, start=1):
            vec_sim_map[cid] = sim
            if cid in chunks_by_id:
                scores[cid] = scores.get(cid, 0.0) + w_vec / (rrf_k + rank)

        # Cross-language parity boost: Russian queries against English code lack BM25 hits
        if self.embedder.is_semantic and effective_kinds is None and _CYRILLIC_RE.search(query):
            code_kind_set = set(CODE_KINDS)
            for cid, sim in vec_ranks[:20]:
                row = chunks_by_id.get(cid)
                if row and row["kind"] in code_kind_set and sim >= 0.35:
                    scores[cid] = scores.get(cid, 0.0) + 0.006

        # Symbol & path exact/substring match boost
        q_tokens = {t.lower() for t in _QUERY_TOKEN_RE.findall(query)}
        for cid, row in chunks_by_id.items():
            sym_low = row["symbol_name"].lower()
            path_low = row["rel_path"].lower()
            stem_low = Path(path_low).stem.lower()
            boost = 0.0
            for tok in q_tokens:
                if sym_low and (tok == sym_low or sym_low.endswith(f".{tok}")):
                    boost += 0.025
                elif sym_low and tok in sym_low:
                    boost += 0.010
                if tok == stem_low:
                    boost += 0.018
                elif tok in path_low:
                    boost += 0.006
            scores[cid] = scores.get(cid, 0.0) + boost

        ranked_ids: list[str] = []
        per_file_counts: dict[str, int] = {}
        for cid in sorted(scores.keys(), key=lambda c: -scores[c]):
            row = chunks_by_id.get(cid)
            if not row:
                continue
            rp = row["rel_path"]
            cnt = per_file_counts.get(rp, 0)
            if cnt >= effective_max_per_file:
                continue
            per_file_counts[rp] = cnt + 1
            ranked_ids.append(cid)
            if len(ranked_ids) >= top_k:
                break

        results = []
        for cid in ranked_ids:
            row = chunks_by_id[cid]
            results.append(
                {
                    "rel_path": row["rel_path"],
                    "subsystem": row["subsystem"],
                    "kind": row["kind"],
                    "symbol_name": row["symbol_name"],
                    "start_line": int(row["start_line"]),
                    "end_line": int(row["end_line"]),
                    "summary": row["summary"],
                    "score": round(scores[cid], 5),
                    "vector_sim": round(vec_sim_map.get(cid, 0.0), 4),
                    "snippet": _trim_snippet(row["content"]),
                }
            )

        return {
            "query": query,
            "model_id": self.embedder.model_id,
            "include_tests": effective_tests,
            "count": len(results),
            "results": results,
        }

    def find_symbol(
        self,
        name: str,
        subsystem: str | None = None,
        limit: int = 10,
        auto_refresh: bool = True,
        refresh_embeddings: bool = True,
    ) -> dict:
        """Find symbol definitions and their import relationships."""
        if auto_refresh:
            self.ensure_fresh(check_model=False, embed=refresh_embeddings)
        matches = self.store.query_symbols(name=name, subsystem=subsystem, limit=limit)
        enriched = []
        edge_cache: dict[str, tuple[list[dict], list[dict]]] = {}
        for m in matches:
            rp = m["rel_path"]
            if rp not in edge_cache:
                edge_cache[rp] = self.store.get_file_edges(rp)
            imports, imported_by = edge_cache[rp]
            imports_files = list(dict.fromkeys(e["dst_path"] for e in imports if e["dst_path"]))
            enriched.append(
                {
                    "name": m["name"],
                    "qualified_name": m["qualified_name"],
                    "kind": m["kind"],
                    "subsystem": m["subsystem"],
                    "rel_path": rp,
                    "start_line": int(m["start_line"]),
                    "end_line": int(m["end_line"]),
                    "signature": m["signature"],
                    "docstring": m["docstring"],
                    "imports_files": imports_files,
                    "imported_by": [e["src_path"] for e in imported_by],
                }
            )
        return {"query": name, "count": len(enriched), "symbols": enriched}

    def related_files(
        self,
        rel_path: str,
        top_k: int = 6,
        auto_refresh: bool = True,
        refresh_embeddings: bool = True,
    ) -> dict:
        """Return imports, reverse importers, symbols, and semantically similar files."""
        if auto_refresh:
            self.ensure_fresh(embed=refresh_embeddings)
        norm_path = rel_path.replace("\\", "/").lstrip("./")
        imports, imported_by = self.store.get_file_edges(norm_path)
        syms = self.store.query_symbols(rel_path=norm_path, limit=40)

        similar_files: list[dict] = []
        file_vec = self.store.get_file_embeddings(norm_path, self.embedder.model_id)
        if file_vec is not None:
            chunk_ids, rel_paths, _subsystems, _kinds, is_tests, mat = self._get_vector_cache()
            if chunk_ids and mat.size > 0 and file_vec.shape[0] == mat.shape[1]:
                mask = (~is_tests) & np.asarray([p != norm_path for p in rel_paths], dtype=bool)
                valid_idx = np.flatnonzero(mask)
                if valid_idx.size > 0:
                    sims = mat[valid_idx] @ file_vec
                    top_n = min(int(valid_idx.size), 60)
                    order = np.argsort(-sims)[:top_n]
                    cand_ids = [chunk_ids[int(valid_idx[int(p)])] for p in order]
                    meta = self.store.get_chunks_by_ids(cand_ids, include_tests=False)
                    seen_paths = {norm_path}
                    for p in order:
                        cid = chunk_ids[int(valid_idx[int(p)])]
                        row = meta.get(cid)
                        if not row or row["rel_path"] in seen_paths:
                            continue
                        seen_paths.add(row["rel_path"])
                        similar_files.append(
                            {
                                "rel_path": row["rel_path"],
                                "subsystem": row["subsystem"],
                                "similarity": round(float(sims[int(p)]), 4),
                                "summary": row["summary"],
                            }
                        )
                        if len(similar_files) >= top_k:
                            break

        return {
            "rel_path": norm_path,
            "imports": imports,
            "imported_by": [e["src_path"] for e in imported_by],
            "symbols": [
                {
                    "name": s["qualified_name"],
                    "kind": s["kind"],
                    "start_line": int(s["start_line"]),
                    "end_line": int(s["end_line"]),
                }
                for s in syms
            ],
            "semantically_related": similar_files,
        }

    def repo_map(
        self,
        subsystem: str | None = None,
        auto_refresh: bool = True,
        refresh_embeddings: bool = True,
    ) -> dict:
        """Return a live architectural map of the repository."""
        if auto_refresh:
            self.ensure_fresh(check_model=False, embed=refresh_embeddings)
        return build_live_map(self.store, subsystem=subsystem)

    def status(self) -> dict:
        """Return index statistics, active embedder, and staleness check."""
        scanned = self.scan_workspace()
        db_files = self.store.get_files_map()
        changed, deleted = self._stale_summary(scanned, db_files)
        stats = self.store.get_stats()
        db_size = self.config.db_path.stat().st_size if self.config.db_path.exists() else 0
        indexed_model = stats["embedding_model"]
        model_mismatch = bool(
            indexed_model and indexed_model != "none" and indexed_model != self.embedder.model_id
        )
        missing_emb = (
            self.store.count_chunks_needing_embedding(self.embedder.model_id)
            if self.embedder.is_semantic and not model_mismatch
            else 0
        )
        result = {
            "root_dir": str(self.config.root_dir),
            "db_path": str(self.config.db_path),
            "db_size_kb": round(db_size / 1024.0, 1),
            "active_embedder": self.embedder.model_id,
            "indexed_model": indexed_model,
            "model_mismatch": model_mismatch,
            "degraded_embedder": self._embedder_degraded(),
            "is_semantic": self.embedder.is_semantic,
            "stale_changed_files": len(changed),
            "stale_deleted_files": len(deleted),
            "chunks_missing_embeddings": missing_emb,
            "stats": stats,
        }
        hints: list[str] = []
        if model_mismatch:
            hints.append(
                "Index was built with another model; semantic search falls back to BM25. "
                "Restart the MCP server if its config is stale, or run `cli.py index` / "
                "rag_reindex to migrate the index to the active model."
            )
        if missing_emb > 0:
            hints.append(
                f"{missing_emb} chunk(s) lack embeddings for {self.embedder.model_id}. "
                "Run `python tools/project_rag/cli.py index` or `rag_reindex` to compute missing vectors."
            )
        if hints:
            result["hint"] = " ".join(hints)
        return result
