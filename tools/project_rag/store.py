"""SQLite WAL storage, FTS5 BM25 search, vector blobs, and symbol/edge tables."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import numpy as np

from tools.project_rag.chunkers import ChunkRecord, EdgeRecord, RouterMountRecord, SymbolRecord

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u0400-\u04FF]+")
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])|([A-Z]+)([A-Z][a-z])")
_CYRILLIC_WORD_RE = re.compile(r"^[\u0400-\u04FF]+$")
_FTS_STOPWORDS: frozenset[str] = frozenset(
    {
        "как",
        "что",
        "где",
        "какие",
        "какой",
        "какая",
        "какое",
        "есть",
        "это",
        "для",
        "при",
        "или",
        "под",
        "над",
        "без",
        "про",
        "через",
        "после",
        "перед",
        "между",
        "из",
        "на",
        "по",
        "от",
        "до",
        "за",
        "не",
        "ли",
        "бы",
        "же",
        "the",
        "and",
        "for",
        "with",
        "how",
        "what",
        "where",
        "when",
        "why",
        "from",
        "that",
        "this",
        "into",
        "are",
        "does",
        "can",
    }
)
_RU_ENDINGS: tuple[str, ...] = (
    "ться",
    "ется",
    "ются",
    "ение",
    "ание",
    "ость",
    "ами",
    "ями",
    "ого",
    "его",
    "ому",
    "ему",
    "ыми",
    "ими",
    "ает",
    "яет",
    "ить",
    "ать",
    "ять",
    "ов",
    "ев",
    "ей",
    "ий",
    "ый",
    "ой",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ом",
    "ем",
    "ам",
    "ям",
    "ах",
    "ях",
    "у",
    "ю",
    "а",
    "я",
    "е",
    "и",
    "ы",
    "о",
)
_T = TypeVar("_T")


def _batched(items: list[_T], size: int = 500) -> Iterator[list[_T]]:
    """Yield successive chunks of items to stay within SQLite variable limits."""
    for idx in range(0, len(items), size):
        yield items[idx : idx + size]


@dataclass(slots=True)
class FileMeta:
    """Tracked file metadata for incremental indexing."""

    rel_path: str
    sha256: str
    mtime: float
    size_bytes: int
    subsystem: str
    language: str
    is_test: bool
    indexed_at: str


def _ru_stem(word: str) -> str | None:
    if len(word) < 5 or not _CYRILLIC_WORD_RE.match(word):
        return None
    for suf in _RU_ENDINGS:
        if word.endswith(suf):
            stem = word[: -len(suf)]
            if len(stem) >= 4:
                return stem
    return None


def build_fts_query(raw_query: str) -> str:
    """Convert arbitrary user text into a safe SQLite FTS5 MATCH expression."""
    raw_tokens = _FTS_TOKEN_RE.findall(raw_query)
    if not raw_tokens:
        return ""

    expanded_tokens: list[str] = []
    for tok in raw_tokens:
        low = tok.lower()
        expanded_tokens.append(low)
        if "_" in tok or any(c.isupper() for c in tok[1:]):
            camel = _CAMEL_SPLIT_RE.sub(
                lambda m: f"{m.group(1) or m.group(3)} {m.group(2) or m.group(4)}",
                tok,
            )
            for part in camel.replace("_", " ").split():
                p_low = part.lower()
                if len(p_low) >= 2:
                    expanded_tokens.append(p_low)

    filtered = [t for t in expanded_tokens if len(t) >= 2 and t not in _FTS_STOPWORDS]
    candidates = filtered if filtered else [t for t in expanded_tokens if len(t) >= 2]
    if not candidates:
        candidates = expanded_tokens

    terms: list[str] = []
    seen: set[str] = set()
    for tok in candidates:
        exact = f'"{tok}"'
        if exact not in seen:
            seen.add(exact)
            terms.append(exact)
        stem = _ru_stem(tok)
        if stem:
            pref = f'"{stem}"*'
            if pref not in seen:
                seen.add(pref)
                terms.append(pref)

    # Use OR so multilingual/multi-word queries retrieve partial overlaps,
    # while BM25 naturally ranks chunks matching more query terms highest.
    return " OR ".join(terms[:32])


class RagStore:
    """Persistent SQLite storage for chunks, FTS5 index, embeddings, symbols, and edges."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self._needs_schema_init():
            self.init_schema()

    def _needs_schema_init(self) -> bool:
        if not self.db_path.is_file() or self.db_path.stat().st_size == 0:
            return True
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='router_mounts'"
            ).fetchone()
            return row is None
        except sqlite3.OperationalError:
            return True
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=30000;")
        return conn

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        """Open a SQLite transaction and close the connection cleanly on exit."""
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_schema(self) -> None:
        """Create tables, indexes, and FTS5 virtual table if absent."""
        with self.session() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS files (
                    rel_path TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    subsystem TEXT NOT NULL,
                    language TEXT NOT NULL,
                    is_test INTEGER NOT NULL,
                    indexed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id TEXT PRIMARY KEY,
                    rel_path TEXT NOT NULL,
                    subsystem TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    symbol_name TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    content TEXT NOT NULL,
                    search_text TEXT NOT NULL,
                    is_test INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_rel_path ON chunks(rel_path);
                CREATE INDEX IF NOT EXISTS idx_chunks_subsystem ON chunks(subsystem);
                CREATE INDEX IF NOT EXISTS idx_chunks_symbol_name ON chunks(symbol_name);

                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    chunk_id UNINDEXED,
                    rel_path,
                    symbol_name,
                    summary,
                    search_text,
                    tokenize='unicode61 remove_diacritics 0'
                );

                CREATE TABLE IF NOT EXISTS chunk_embeddings (
                    chunk_id TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector BLOB NOT NULL
                );

                CREATE TABLE IF NOT EXISTS symbols (
                    symbol_id TEXT PRIMARY KEY,
                    rel_path TEXT NOT NULL,
                    subsystem TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    qualified_name TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    docstring TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    extra_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
                CREATE INDEX IF NOT EXISTS idx_symbols_rel_path ON symbols(rel_path);
                CREATE INDEX IF NOT EXISTS idx_symbols_kind ON symbols(kind);

                CREATE TABLE IF NOT EXISTS edges (
                    src_path TEXT NOT NULL,
                    dst_module TEXT NOT NULL,
                    dst_path TEXT,
                    edge_kind TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_path);
                CREATE INDEX IF NOT EXISTS idx_edges_dst_path ON edges(dst_path);
                CREATE INDEX IF NOT EXISTS idx_edges_dst_mod ON edges(dst_module);

                CREATE TABLE IF NOT EXISTS router_mounts (
                    src_path TEXT NOT NULL,
                    target_module TEXT NOT NULL,
                    prefix TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_router_mounts_src ON router_mounts(src_path);
                """
            )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self.session() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(
        self,
        key: str,
        value: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        sql = (
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
        if conn is not None:
            conn.execute(sql, (key, value))
            return
        with self.session() as owned_conn:
            owned_conn.execute(sql, (key, value))

    def get_files_map(self) -> dict[str, FileMeta]:
        with self.session() as conn:
            rows = conn.execute("SELECT * FROM files").fetchall()
        return {
            r["rel_path"]: FileMeta(
                rel_path=r["rel_path"],
                sha256=r["sha256"],
                mtime=float(r["mtime"]),
                size_bytes=int(r["size_bytes"]),
                subsystem=r["subsystem"],
                language=r["language"],
                is_test=bool(r["is_test"]),
                indexed_at=r["indexed_at"],
            )
            for r in rows
        }

    def _delete_file_rows(self, conn: sqlite3.Connection, rel_paths: list[str]) -> None:
        if not rel_paths:
            return
        for path_batch in _batched(rel_paths, 500):
            placeholders = ",".join("?" for _ in path_batch)
            chunk_rows = conn.execute(
                f"SELECT chunk_id FROM chunks WHERE rel_path IN ({placeholders})",
                path_batch,
            ).fetchall()
            chunk_ids = [r["chunk_id"] for r in chunk_rows]
            for cid_batch in _batched(chunk_ids, 500):
                c_placeholders = ",".join("?" for _ in cid_batch)
                conn.execute(
                    f"DELETE FROM chunks_fts WHERE chunk_id IN ({c_placeholders})",
                    cid_batch,
                )
                conn.execute(
                    f"DELETE FROM chunk_embeddings WHERE chunk_id IN ({c_placeholders})",
                    cid_batch,
                )
            conn.execute(f"DELETE FROM chunks WHERE rel_path IN ({placeholders})", path_batch)
            conn.execute(f"DELETE FROM symbols WHERE rel_path IN ({placeholders})", path_batch)
            conn.execute(f"DELETE FROM edges WHERE src_path IN ({placeholders})", path_batch)
            conn.execute(f"DELETE FROM router_mounts WHERE src_path IN ({placeholders})", path_batch)
            conn.execute(f"DELETE FROM files WHERE rel_path IN ({placeholders})", path_batch)

    def delete_files(
        self,
        rel_paths: list[str],
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if not rel_paths:
            return
        if conn is not None:
            self._delete_file_rows(conn, rel_paths)
            return
        with self.session() as owned_conn:
            self._delete_file_rows(owned_conn, rel_paths)

    def update_file_mtime(
        self,
        rel_path: str,
        mtime: float,
        size_bytes: int,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Persist refreshed mtime/size when file content SHA-256 is unchanged."""
        sql = "UPDATE files SET mtime = ?, size_bytes = ? WHERE rel_path = ?"
        if conn is not None:
            conn.execute(sql, (mtime, size_bytes, rel_path))
            return
        with self.session() as owned_conn:
            owned_conn.execute(sql, (mtime, size_bytes, rel_path))

    def _write_file_data(
        self,
        conn: sqlite3.Connection,
        file_meta: FileMeta,
        chunks: list[ChunkRecord],
        symbols: list[SymbolRecord],
        edges: list[EdgeRecord],
        embeddings: np.ndarray,
        model_id: str,
        router_mounts: list[RouterMountRecord] | None = None,
        *,
        write_embeddings: bool = True,
    ) -> None:
        self._delete_file_rows(conn, [file_meta.rel_path])
        conn.execute(
            "INSERT INTO files(rel_path, sha256, mtime, size_bytes, subsystem, language, is_test, indexed_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                file_meta.rel_path,
                file_meta.sha256,
                file_meta.mtime,
                file_meta.size_bytes,
                file_meta.subsystem,
                file_meta.language,
                int(file_meta.is_test),
                file_meta.indexed_at,
            ),
        )
        if chunks:
            conn.executemany(
                "INSERT INTO chunks(chunk_id, rel_path, subsystem, kind, symbol_name, "
                "start_line, end_line, summary, content, search_text, is_test) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c.chunk_id,
                        c.rel_path,
                        c.subsystem,
                        c.kind,
                        c.symbol_name,
                        c.start_line,
                        c.end_line,
                        c.summary,
                        c.content,
                        c.search_text,
                        int(c.is_test),
                    )
                    for c in chunks
                ],
            )
            conn.executemany(
                "INSERT INTO chunks_fts(chunk_id, rel_path, symbol_name, summary, search_text) "
                "VALUES(?, ?, ?, ?, ?)",
                [
                    (c.chunk_id, c.rel_path, c.symbol_name, c.summary, c.search_text)
                    for c in chunks
                ],
            )
            dim = int(embeddings.shape[1]) if embeddings.size else 0
            if write_embeddings:
                conn.executemany(
                    "INSERT INTO chunk_embeddings(chunk_id, model_id, dim, vector) VALUES(?, ?, ?, ?)",
                    [
                        (c.chunk_id, model_id, dim, embeddings[i].astype(np.float32).tobytes())
                        for i, c in enumerate(chunks)
                    ],
                )
        if symbols:
            conn.executemany(
                "INSERT INTO symbols(symbol_id, rel_path, subsystem, kind, name, qualified_name, "
                "signature, docstring, start_line, end_line, extra_json) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        s.symbol_id,
                        s.rel_path,
                        s.subsystem,
                        s.kind,
                        s.name,
                        s.qualified_name,
                        s.signature,
                        s.docstring,
                        s.start_line,
                        s.end_line,
                        s.extra_json,
                    )
                    for s in symbols
                ],
            )
        if edges:
            conn.executemany(
                "INSERT INTO edges(src_path, dst_module, dst_path, edge_kind) VALUES(?, ?, ?, ?)",
                [(e.src_path, e.dst_module, e.dst_path, e.edge_kind) for e in edges],
            )
        if router_mounts:
            conn.executemany(
                "INSERT INTO router_mounts(src_path, target_module, prefix) VALUES(?, ?, ?)",
                [(m.src_path, m.target_module, m.prefix) for m in router_mounts],
            )

    def replace_file_data(
        self,
        file_meta: FileMeta,
        chunks: list[ChunkRecord],
        symbols: list[SymbolRecord],
        edges: list[EdgeRecord],
        embeddings: np.ndarray,
        model_id: str,
        conn: sqlite3.Connection | None = None,
        router_mounts: list[RouterMountRecord] | None = None,
        *,
        write_embeddings: bool = True,
    ) -> None:
        """Atomically replace all index rows for one file."""
        if conn is not None:
            self._write_file_data(
                conn,
                file_meta,
                chunks,
                symbols,
                edges,
                embeddings,
                model_id,
                router_mounts=router_mounts,
                write_embeddings=write_embeddings,
            )
            return
        with self.session() as owned_conn:
            self._write_file_data(
                owned_conn,
                file_meta,
                chunks,
                symbols,
                edges,
                embeddings,
                model_id,
                router_mounts=router_mounts,
                write_embeddings=write_embeddings,
            )

    def count_chunks_needing_embedding(self, model_id: str) -> int:
        """Count chunks lacking an embedding for model_id (cheap health check)."""
        with self.session() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM chunks c "
                "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.chunk_id "
                "WHERE ce.chunk_id IS NULL OR ce.model_id != ?",
                (model_id,),
            ).fetchone()
        return int(row[0])

    def load_chunks_needing_embedding(self, model_id: str) -> list[dict]:
        """Return only chunks that lack an embedding for model_id."""
        with self.session() as conn:
            rows = conn.execute(
                "SELECT c.chunk_id, c.rel_path, c.summary, c.content, c.symbol_name, c.kind "
                "FROM chunks c "
                "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.chunk_id "
                "WHERE ce.chunk_id IS NULL OR ce.model_id != ? "
                "ORDER BY c.rel_path, c.start_line",
                (model_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_embeddings(
        self,
        chunk_ids: list[str],
        embeddings: np.ndarray,
        model_id: str,
        conn: sqlite3.Connection | None = None,
        prune_other_models: bool = True,
    ) -> None:
        """Insert or update embeddings for specific chunks and optionally drop stale-model rows."""
        dim = int(embeddings.shape[1]) if embeddings.size else 0

        def _apply(target: sqlite3.Connection) -> None:
            if prune_other_models:
                target.execute("DELETE FROM chunk_embeddings WHERE model_id != ?", (model_id,))
            if chunk_ids:
                target.executemany(
                    "INSERT INTO chunk_embeddings(chunk_id, model_id, dim, vector) VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(chunk_id) DO UPDATE SET model_id = excluded.model_id, "
                    "dim = excluded.dim, vector = excluded.vector",
                    [
                        (cid, model_id, dim, embeddings[i].astype(np.float32).tobytes())
                        for i, cid in enumerate(chunk_ids)
                    ],
                )

        if conn is not None:
            _apply(conn)
            return
        with self.session() as owned_conn:
            _apply(owned_conn)

    def prune_stale_embeddings(self, model_id: str) -> None:
        """Remove embeddings belonging to models other than model_id."""
        with self.session() as conn:
            conn.execute("DELETE FROM chunk_embeddings WHERE model_id != ?", (model_id,))

    def update_edge_targets(
        self,
        updates: list[tuple[str | None, str, str]],
        delete_unresolved_members: list[tuple[str, str]] | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Bulk-update resolved dst_path values and prune non-module import_member rows."""

        def _apply(target: sqlite3.Connection) -> None:
            if updates:
                target.executemany(
                    "UPDATE edges SET dst_path = ? WHERE src_path = ? AND dst_module = ?",
                    updates,
                )
            if delete_unresolved_members:
                target.executemany(
                    "DELETE FROM edges WHERE src_path = ? AND dst_module = ? AND edge_kind = 'import_member'",
                    delete_unresolved_members,
                )

        if conn is not None:
            _apply(conn)
            return
        with self.session() as owned_conn:
            _apply(owned_conn)

    def get_all_edges(self) -> list[dict]:
        with self.session() as conn:
            rows = conn.execute("SELECT src_path, dst_module, dst_path, edge_kind FROM edges").fetchall()
        return [dict(r) for r in rows]

    def get_all_router_mounts(self) -> list[dict]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT src_path, target_module, prefix FROM router_mounts ORDER BY src_path, target_module"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_chunks_for_files(self, rel_paths: list[str]) -> list[dict]:
        if not rel_paths:
            return []
        rows_out: list[dict] = []
        with self.session() as conn:
            for batch in _batched(rel_paths, 500):
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    "SELECT chunk_id, rel_path, kind, symbol_name, start_line, end_line, summary, content, search_text "
                    f"FROM chunks WHERE rel_path IN ({placeholders}) ORDER BY rel_path, start_line",
                    batch,
                ).fetchall()
                rows_out.extend(dict(r) for r in rows)
        return rows_out

    def update_endpoint_symbols_and_chunks(
        self,
        symbol_updates: list[tuple[str, str, str, str]],
        chunk_updates: list[tuple[str, str, str]],
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Update resolved endpoint symbol names/metadata and matching chunk summaries/FTS rows."""

        def _apply(target: sqlite3.Connection) -> None:
            if symbol_updates:
                target.executemany(
                    "UPDATE symbols SET name = ?, qualified_name = ?, extra_json = ? WHERE symbol_id = ?",
                    symbol_updates,
                )
            if chunk_updates:
                for new_summary, new_search_text, chunk_id in chunk_updates:
                    target.execute(
                        "UPDATE chunks SET summary = ?, search_text = ? WHERE chunk_id = ?",
                        (new_summary, new_search_text, chunk_id),
                    )
                    row = target.execute(
                        "SELECT chunk_id, rel_path, symbol_name, summary, search_text "
                        "FROM chunks WHERE chunk_id = ?",
                        (chunk_id,),
                    ).fetchone()
                    if row is not None:
                        target.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (chunk_id,))
                        target.execute(
                            "INSERT INTO chunks_fts(chunk_id, rel_path, symbol_name, summary, search_text) "
                            "VALUES(?, ?, ?, ?, ?)",
                            (
                                row["chunk_id"],
                                row["rel_path"],
                                row["symbol_name"],
                                row["summary"],
                                row["search_text"],
                            ),
                        )

        if conn is not None:
            _apply(conn)
            return
        with self.session() as owned_conn:
            _apply(owned_conn)

    def fts_search(
        self,
        query: str,
        subsystem: str | None = None,
        kinds: list[str] | None = None,
        include_tests: bool = False,
        limit: int = 40,
    ) -> list[dict]:
        """Run BM25 FTS5 search with optional metadata filters."""
        fts_expr = build_fts_query(query)
        if not fts_expr:
            return []
        where_clauses = ["chunks_fts MATCH ?"]
        params: list[object] = [fts_expr]
        if subsystem:
            where_clauses.append("c.subsystem = ?")
            params.append(subsystem)
        if not include_tests:
            where_clauses.append("c.is_test = 0")
        if kinds:
            placeholders = ",".join("?" for _ in kinds)
            where_clauses.append(f"c.kind IN ({placeholders})")
            params.extend(kinds)

        sql = (
            "SELECT c.chunk_id, c.rel_path, c.subsystem, c.kind, c.symbol_name, "
            "c.start_line, c.end_line, c.summary, c.content, c.is_test, "
            "bm25(chunks_fts, 0.0, 2.0, 3.0, 2.5, 1.0) AS bm25_rank "
            "FROM chunks_fts "
            "JOIN chunks c ON c.chunk_id = chunks_fts.chunk_id "
            f"WHERE {' AND '.join(where_clauses)} "
            "ORDER BY bm25_rank ASC "
            "LIMIT ?"
        )
        params.append(limit)
        with self.session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def load_embeddings_matrix(self, model_id: str) -> tuple[list[str], np.ndarray]:
        """Load all vectors for model_id into an aligned list of chunk_ids and float32 matrix."""
        with self.session() as conn:
            rows = conn.execute(
                "SELECT chunk_id, dim, vector FROM chunk_embeddings WHERE model_id = ?",
                (model_id,),
            ).fetchall()
        if not rows:
            return [], np.zeros((0, 0), dtype=np.float32)
        dim = int(rows[0]["dim"])
        filtered = [r for r in rows if int(r["dim"]) == dim]
        if not filtered:
            return [], np.zeros((0, 0), dtype=np.float32)
        chunk_ids = [r["chunk_id"] for r in filtered]
        vecs = [np.frombuffer(r["vector"], dtype=np.float32) for r in filtered]
        return chunk_ids, np.vstack(vecs)

    def load_embeddings_with_meta(
        self, model_id: str
    ) -> tuple[list[str], list[str], list[str], list[str], np.ndarray, np.ndarray]:
        """Load vectors alongside chunk metadata for pre-filtered similarity search."""
        with self.session() as conn:
            rows = conn.execute(
                "SELECT ce.chunk_id, ce.dim, ce.vector, c.rel_path, c.subsystem, c.kind, c.is_test "
                "FROM chunk_embeddings ce "
                "JOIN chunks c ON c.chunk_id = ce.chunk_id "
                "WHERE ce.model_id = ?",
                (model_id,),
            ).fetchall()
        if not rows:
            return [], [], [], [], np.zeros(0, dtype=bool), np.zeros((0, 0), dtype=np.float32)
        dim = int(rows[0]["dim"])
        filtered = [r for r in rows if int(r["dim"]) == dim]
        if not filtered:
            return [], [], [], [], np.zeros(0, dtype=bool), np.zeros((0, 0), dtype=np.float32)
        chunk_ids = [r["chunk_id"] for r in filtered]
        rel_paths = [r["rel_path"] for r in filtered]
        subsystems = [r["subsystem"] for r in filtered]
        kinds = [r["kind"] for r in filtered]
        is_tests = np.asarray([bool(r["is_test"]) for r in filtered], dtype=bool)
        vecs = [np.frombuffer(r["vector"], dtype=np.float32) for r in filtered]
        return chunk_ids, rel_paths, subsystems, kinds, is_tests, np.vstack(vecs)

    def get_chunks_by_ids(
        self,
        chunk_ids: list[str],
        subsystem: str | None = None,
        kinds: list[str] | None = None,
        include_tests: bool = False,
    ) -> dict[str, dict]:
        if not chunk_ids:
            return {}
        results: dict[str, dict] = {}
        with self.session() as conn:
            for cid_batch in _batched(chunk_ids, 500):
                placeholders = ",".join("?" for _ in cid_batch)
                where = [f"chunk_id IN ({placeholders})"]
                params: list[object] = list(cid_batch)
                if subsystem:
                    where.append("subsystem = ?")
                    params.append(subsystem)
                if not include_tests:
                    where.append("is_test = 0")
                if kinds:
                    k_ph = ",".join("?" for _ in kinds)
                    where.append(f"kind IN ({k_ph})")
                    params.extend(kinds)
                sql = (
                    "SELECT chunk_id, rel_path, subsystem, kind, symbol_name, "
                    "start_line, end_line, summary, content, is_test "
                    f"FROM chunks WHERE {' AND '.join(where)}"
                )
                rows = conn.execute(sql, params).fetchall()
                for r in rows:
                    results[r["chunk_id"]] = dict(r)
        return results

    def get_file_embeddings(self, rel_path: str, model_id: str) -> np.ndarray | None:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT ce.dim, ce.vector FROM chunk_embeddings ce "
                "JOIN chunks c ON c.chunk_id = ce.chunk_id "
                "WHERE c.rel_path = ? AND ce.model_id = ?",
                (rel_path, model_id),
            ).fetchall()
        if not rows:
            return None
        target_dim = int(rows[0]["dim"])
        vecs: list[np.ndarray] = []
        for r in rows:
            if int(r["dim"]) != target_dim:
                continue
            arr = np.frombuffer(r["vector"], dtype=np.float32)
            if arr.shape == (target_dim,):
                vecs.append(arr)
        if not vecs:
            return None
        mean = np.mean(np.vstack(vecs), axis=0)
        norm = float(np.linalg.norm(mean))
        return (mean / norm).astype(np.float32) if norm > 1e-12 else None

    @staticmethod
    def _escape_like(value: str) -> str:
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def query_symbols(
        self,
        name: str | None = None,
        subsystem: str | None = None,
        kind: str | None = None,
        rel_path: str | None = None,
        limit: int = 30,
    ) -> list[dict]:
        where: list[str] = ["1=1"]
        params: list[object] = []
        escaped_lower = self._escape_like(name.lower()) if name else ""
        if name:
            where.append("(LOWER(name) LIKE ? ESCAPE '\\' OR LOWER(qualified_name) LIKE ? ESCAPE '\\')")
            pat = f"%{escaped_lower}%"
            params.extend([pat, pat])
        if subsystem:
            where.append("subsystem = ?")
            params.append(subsystem)
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if rel_path:
            where.append("rel_path = ?")
            params.append(rel_path)

        order_by = "rel_path, start_line"
        if name:
            order_by = (
                "CASE WHEN LOWER(name) = ? THEN 0 "
                "WHEN LOWER(name) LIKE ? ESCAPE '\\' THEN 1 ELSE 2 END, start_line"
            )
            params.extend([name.lower(), f"{escaped_lower}%"])
        params.append(max(1, int(limit)))
        sql = f"SELECT * FROM symbols WHERE {' AND '.join(where)} ORDER BY {order_by} LIMIT ?"
        with self.session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_file_edges(self, rel_path: str) -> tuple[list[dict], list[dict]]:
        """Return (imports, imported_by) for rel_path."""
        with self.session() as conn:
            imports = conn.execute(
                "SELECT dst_module, dst_path, edge_kind FROM edges WHERE src_path = ? ORDER BY dst_module",
                (rel_path,),
            ).fetchall()
            imported_by = conn.execute(
                "SELECT DISTINCT src_path, edge_kind FROM edges WHERE dst_path = ? ORDER BY src_path",
                (rel_path,),
            ).fetchall()
        return [dict(r) for r in imports], [dict(r) for r in imported_by]

    def get_stats(self) -> dict:
        with self.session() as conn:
            files_count = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            chunks_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            symbols_count = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            edges_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            emb_count = conn.execute("SELECT COUNT(*) FROM chunk_embeddings").fetchone()[0]
            subsystems = conn.execute(
                "SELECT subsystem, COUNT(*) AS file_count FROM files GROUP BY subsystem ORDER BY file_count DESC"
            ).fetchall()
            meta_rows = conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('embedding_model', 'last_indexed_at')"
            ).fetchall()
        meta_map = {str(r["key"]): str(r["value"]) for r in meta_rows}
        return {
            "files": int(files_count),
            "chunks": int(chunks_count),
            "symbols": int(symbols_count),
            "edges": int(edges_count),
            "embeddings": int(emb_count),
            "subsystems": {r["subsystem"]: int(r["file_count"]) for r in subsystems},
            "embedding_model": meta_map.get("embedding_model", "none"),
            "last_indexed_at": meta_map.get("last_indexed_at", ""),
        }
