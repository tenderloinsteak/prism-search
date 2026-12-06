"""SQLite WAL / ephemeral store for document cache, FTS5 chunks, frontiers, evidence, and health."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel

from prism_search.contracts import (
    HANDLE_HINT,
    DocumentSignals,
    ErrorCode,
    FetchedDocument,
    PassageChunk,
    PrismError,
    TemporalFacts,
    Temporality,
)
from prism_search.embedder import pack_vector, unpack_vector
from prism_search.security import scrub_url_credentials

TTL_BY_TEMPORALITY: dict[Temporality, int] = {
    Temporality.LIVE_WINDOW: 1800,
    Temporality.VERSIONED: 86400,
    Temporality.EVERGREEN: 604800,
}

_FTS_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+|[\uac00-\ud7a3]+|[\u3040-\u30ff\u4e00-\u9fff]+")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    url TEXT PRIMARY KEY,
    final_url TEXT NOT NULL,
    host TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    lang TEXT,
    content_text TEXT NOT NULL,
    content_markdown TEXT NOT NULL DEFAULT '',
    content_sha256 TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    temporal_json TEXT NOT NULL,
    signals_json TEXT NOT NULL,
    raw_html_bytes INTEGER NOT NULL DEFAULT 0,
    accessed_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_expires_at ON documents(expires_at);
CREATE INDEX IF NOT EXISTS idx_documents_accessed_at ON documents(accessed_at);
CREATE INDEX IF NOT EXISTS idx_documents_final_url ON documents(final_url);
CREATE INDEX IF NOT EXISTS idx_documents_sha256 ON documents(content_sha256);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL REFERENCES documents(url) ON DELETE CASCADE,
    chunk_idx INTEGER NOT NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB,
    UNIQUE(url, chunk_idx)
);

CREATE INDEX IF NOT EXISTS idx_chunks_url ON chunks(url);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text,
    url UNINDEXED,
    chunk_idx UNINDEXED,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS frontiers (
    frontier_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    axes_json TEXT NOT NULL,
    constraints_json TEXT NOT NULL,
    current_ring INTEGER NOT NULL DEFAULT 0,
    seen_urls_json TEXT NOT NULL DEFAULT '[]',
    emergent_signals_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS frontier_queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    frontier_id TEXT NOT NULL REFERENCES frontiers(frontier_id) ON DELETE CASCADE,
    ring INTEGER NOT NULL,
    query_text TEXT NOT NULL,
    query_embedding BLOB,
    providers_json TEXT NOT NULL DEFAULT '[]',
    hit_count INTEGER NOT NULL DEFAULT 0,
    executed_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_frontier_queries_fid ON frontier_queries(frontier_id);

CREATE TABLE IF NOT EXISTS frontier_leases (
    frontier_id TEXT PRIMARY KEY REFERENCES frontiers(frontier_id) ON DELETE CASCADE,
    token TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_bundles (
    evidence_id TEXT PRIMARY KEY,
    frontier_id TEXT,
    tool_name TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_created_at ON evidence_bundles(created_at);
CREATE INDEX IF NOT EXISTS idx_evidence_frontier_id ON evidence_bundles(frontier_id);

CREATE TABLE IF NOT EXISTS provider_health (
    provider TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    total_successes INTEGER NOT NULL DEFAULT 0,
    total_failures INTEGER NOT NULL DEFAULT 0,
    last_error_code TEXT,
    last_failure_at INTEGER,
    last_success_at INTEGER,
    benched_until INTEGER NOT NULL DEFAULT 0
);
"""


def _default_db_path() -> Path:
    base = os.environ.get("PRISM_CACHE_DIR")
    if base:
        return Path(base).expanduser() / "store.sqlite"
    return Path.home() / ".cache" / "prism-search" / "store.sqlite"


def _json_default(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if isinstance(obj, set):
        return sorted(obj)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (dt.date, dt.datetime)):
        return obj.isoformat()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _to_json(data: Any) -> str:
    if isinstance(data, BaseModel):
        return data.model_dump_json()
    return json.dumps(data, ensure_ascii=False, default=_json_default)


def _pack_embedding(
    vec: np.ndarray | bytes | bytearray | memoryview | Sequence[float] | None,
) -> bytes | None:
    if vec is None:
        return None
    if isinstance(vec, (bytes, bytearray, memoryview)):
        return bytes(vec)
    if isinstance(vec, np.ndarray):
        return pack_vector(vec)
    return pack_vector(np.asarray(vec, dtype=np.float32))


def _unpack_embedding(blob: bytes | None) -> np.ndarray | None:
    if blob is None:
        return None
    if len(blob) % 4 != 0:
        return np.frombuffer(blob, dtype=np.uint8).copy()
    return unpack_vector(blob)


def _build_fts_query(query: str) -> tuple[str, list[str]]:
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in _FTS_TOKEN_RE.findall(query):
        low = raw.lower()
        if low not in seen:
            seen.add(low)
            tokens.append(raw)
    if not tokens:
        return "", []
    parts = [f'"{tok}"*' if len(tok) >= 2 else f'"{tok}"' for tok in tokens]
    return " OR ".join(parts), tokens


def _next_utc_midnight_ts(now_ts: int) -> int:
    now_dt = dt.datetime.fromtimestamp(now_ts, tz=dt.UTC)
    next_day = dt.datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=dt.UTC) + dt.timedelta(
        days=1
    )
    return int(next_day.timestamp())


class PrismStore:
    """SQLite WAL (or ephemeral :memory:) persistence layer for Prism Search."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        ephemeral: bool = False,
        max_cache_mb: int | None = None,
    ) -> None:
        env_ephemeral = os.environ.get("PRISM_EPHEMERAL", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        self.ephemeral = bool(ephemeral or (db_path is None and env_ephemeral))
        if max_cache_mb is None:
            max_cache_mb = int(os.environ.get("PRISM_MAX_CACHE_MB", "256"))
        self.max_cache_mb = max(0, max_cache_mb)
        self._lock = threading.RLock()
        self._closed = False

        if self.ephemeral:
            self.db_path: Path | None = None
            target = ":memory:"
        else:
            resolved = Path(db_path).expanduser() if db_path is not None else _default_db_path()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = resolved
            target = str(resolved)

        self._conn = sqlite3.connect(target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            if not self.ephemeral:
                self._conn.execute("PRAGMA busy_timeout = 5000;")
                # SQLite can return SQLITE_BUSY immediately when two first-openers
                # both try to upgrade a brand-new database to WAL mode.
                deadline = time.monotonic() + 5
                while True:
                    try:
                        self._conn.execute("PRAGMA journal_mode = WAL;").fetchone()
                        break
                    except sqlite3.OperationalError as exc:
                        if (
                            exc.sqlite_errorcode != sqlite3.SQLITE_BUSY
                            or time.monotonic() >= deadline
                        ):
                            raise
                        time.sleep(0.02)
                self._conn.execute("PRAGMA synchronous = NORMAL;")
            self._conn.executescript(_SCHEMA_SQL)
            doc_cols = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(documents)").fetchall()
            }
            if "content_markdown" not in doc_cols:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN content_markdown TEXT NOT NULL DEFAULT ''"
                )
            self._conn.commit()

    def __enter__(self) -> PrismStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    # --- Document & Chunk Cache ---

    def save_document(
        self,
        doc: FetchedDocument,
        *,
        ttl_seconds: int = 14400,
        chunk_embeddings: Sequence[np.ndarray | bytes | None] | np.ndarray | None = None,
    ) -> None:
        clean_url = scrub_url_credentials(doc.url)
        clean_final = scrub_url_credentials(doc.final_url)
        fetched_at = int(doc.fetched_at) if doc.fetched_at > 0 else int(time.time())
        expires_at = fetched_at + int(ttl_seconds)

        with self._lock, self._conn:
            # Remove prior FTS rows and chunks before replacing document
            self._conn.execute("DELETE FROM chunks_fts WHERE url = ?", (clean_url,))
            self._conn.execute("DELETE FROM chunks WHERE url = ?", (clean_url,))

            self._conn.execute(
                """
                INSERT INTO documents (
                    url, final_url, host, title, lang, content_text, content_markdown,
                    content_sha256, fetched_at, expires_at, temporal_json, signals_json,
                    raw_html_bytes, accessed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    final_url = excluded.final_url,
                    host = excluded.host,
                    title = excluded.title,
                    lang = excluded.lang,
                    content_text = excluded.content_text,
                    content_markdown = excluded.content_markdown,
                    content_sha256 = excluded.content_sha256,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at,
                    temporal_json = excluded.temporal_json,
                    signals_json = excluded.signals_json,
                    raw_html_bytes = excluded.raw_html_bytes,
                    accessed_at = excluded.accessed_at
                """,
                (
                    clean_url,
                    clean_final,
                    doc.host,
                    doc.title,
                    doc.lang,
                    doc.content_text,
                    doc.content_markdown,
                    doc.content_sha256,
                    fetched_at,
                    expires_at,
                    doc.temporal.model_dump_json(),
                    doc.signals.model_dump_json(),
                    int(doc.raw_html_bytes),
                    fetched_at,
                ),
            )

            emb_count = 0
            if chunk_embeddings is not None:
                emb_count = (
                    int(chunk_embeddings.shape[0])
                    if isinstance(chunk_embeddings, np.ndarray)
                    else len(chunk_embeddings)
                )

            for i, chunk in enumerate(doc.chunks):
                raw_emb = (
                    chunk_embeddings[i]
                    if (chunk_embeddings is not None and i < emb_count)
                    else None
                )
                emb_blob = _pack_embedding(raw_emb)
                cur = self._conn.execute(
                    """
                    INSERT INTO chunks (url, chunk_idx, char_start, char_end, text, embedding)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_url,
                        int(chunk.chunk_idx),
                        int(chunk.char_start),
                        int(chunk.char_end),
                        chunk.text,
                        emb_blob,
                    ),
                )
                row_id = cur.lastrowid
                self._conn.execute(
                    """
                    INSERT INTO chunks_fts (rowid, text, url, chunk_idx)
                    VALUES (?, ?, ?, ?)
                    """,
                    (row_id, chunk.text, clean_url, int(chunk.chunk_idx)),
                )

    def get_cached_document(
        self,
        url: str,
        *,
        now_ts: int | None = None,
        allow_expired: bool = False,
    ) -> FetchedDocument | None:
        clean_url = scrub_url_credentials(url)
        now = int(time.time()) if now_ts is None else int(now_ts)

        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM documents WHERE url = ?",
                (clean_url,),
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    "SELECT * FROM documents WHERE final_url = ? ORDER BY fetched_at DESC LIMIT 1",
                    (clean_url,),
                ).fetchone()
            if row is None:
                return None

            if not allow_expired and int(row["expires_at"]) <= now:
                return None

            doc_url = str(row["url"])
            with self._conn:
                self._conn.execute(
                    "UPDATE documents SET accessed_at = ? WHERE url = ?",
                    (now, doc_url),
                )

            chunk_rows = self._conn.execute(
                """
                SELECT chunk_idx, char_start, char_end, text
                FROM chunks
                WHERE url = ?
                ORDER BY chunk_idx ASC
                """,
                (doc_url,),
            ).fetchall()

        chunks = [
            PassageChunk(
                chunk_idx=int(c["chunk_idx"]),
                char_start=int(c["char_start"]),
                char_end=int(c["char_end"]),
                text=str(c["text"]),
            )
            for c in chunk_rows
        ]
        return FetchedDocument(
            url=doc_url,
            final_url=str(row["final_url"]),
            host=str(row["host"]),
            title=str(row["title"]),
            lang=row["lang"],
            content_text=str(row["content_text"]),
            content_markdown=str(row["content_markdown"] or ""),
            content_sha256=str(row["content_sha256"]),
            fetched_at=int(row["fetched_at"]),
            temporal=TemporalFacts.model_validate_json(row["temporal_json"]),
            signals=DocumentSignals.model_validate_json(row["signals_json"]),
            chunks=chunks,
            raw_html_bytes=int(row["raw_html_bytes"]),
        )

    def search_chunks_fts(
        self,
        query: str,
        *,
        limit: int = 10,
        urls: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0 or not query or not query.strip():
            return []

        fts_query, tokens = _build_fts_query(query)
        if not fts_query:
            return []

        url_filter: list[str] | None = None
        if urls is not None:
            url_filter = list(dict.fromkeys(scrub_url_credentials(u) for u in urls))
            if not url_filter:
                return []

        with self._lock:
            params: list[Any] = [fts_query]
            where_clause = "chunks_fts MATCH ?"
            if url_filter is not None:
                placeholders = ",".join("?" for _ in url_filter)
                where_clause += (
                    f" AND (c.url IN ({placeholders}) OR d.final_url IN ({placeholders}))"
                )
                params.extend(url_filter)
                params.extend(url_filter)
            params.append(int(limit))

            rows = self._conn.execute(
                f"""
                SELECT
                    c.url,
                    d.final_url,
                    d.title,
                    c.chunk_idx,
                    c.char_start,
                    c.char_end,
                    c.text,
                    bm25(chunks_fts) AS bm25_score
                FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.rowid
                JOIN documents d ON d.url = c.url
                WHERE {where_clause}
                ORDER BY bm25_score ASC
                LIMIT ?
                """,
                params,
            ).fetchall()

            if rows:
                return [
                    {
                        "url": str(r["url"]),
                        "final_url": str(r["final_url"]),
                        "title": str(r["title"]),
                        "chunk_idx": int(r["chunk_idx"]),
                        "char_start": int(r["char_start"]),
                        "char_end": int(r["char_end"]),
                        "text": str(r["text"]),
                        "score": float(-r["bm25_score"]),
                    }
                    for r in rows
                ]

            # Substring fallback for CJK compound terms not split by unicode61 whitespace
            like_clauses = " OR ".join("c.text LIKE ?" for _ in tokens)
            like_params: list[Any] = [f"%{t}%" for t in tokens]
            extra_url = ""
            if url_filter is not None:
                placeholders = ",".join("?" for _ in url_filter)
                extra_url = f" AND (c.url IN ({placeholders}) OR d.final_url IN ({placeholders}))"
                like_params.extend(url_filter)
                like_params.extend(url_filter)

            fallback_rows = self._conn.execute(
                f"""
                SELECT c.url, d.final_url, d.title, c.chunk_idx, c.char_start, c.char_end, c.text
                FROM chunks c
                JOIN documents d ON d.url = c.url
                WHERE ({like_clauses}){extra_url}
                LIMIT ?
                """,
                [*like_params, int(limit) * 3],
            ).fetchall()

        scored: list[dict[str, Any]] = []
        low_tokens = [t.lower() for t in tokens]
        for r in fallback_rows:
            text_l = str(r["text"]).lower()
            hits = sum(1 for tok in low_tokens if tok in text_l)
            if hits > 0:
                scored.append(
                    {
                        "url": str(r["url"]),
                        "final_url": str(r["final_url"]),
                        "title": str(r["title"]),
                        "chunk_idx": int(r["chunk_idx"]),
                        "char_start": int(r["char_start"]),
                        "char_end": int(r["char_end"]),
                        "text": str(r["text"]),
                        "score": float(hits) / len(low_tokens),
                    }
                )
        scored.sort(key=lambda item: -item["score"])
        return scored[: int(limit)]

    # --- Progressive Frontier State ---

    def _new_id(self, prefix: str, table: str, col: str) -> str:
        while True:
            candidate = f"{prefix}_{uuid.uuid4().hex[:8]}"
            row = self._conn.execute(
                f"SELECT 1 FROM {table} WHERE {col} = ?",
                (candidate,),
            ).fetchone()
            if row is None:
                return candidate

    def create_frontier(
        self,
        *,
        goal: str,
        axes: dict[str, Any],
        constraints: dict[str, Any],
    ) -> str:
        now = int(time.time())
        with self._lock, self._conn:
            fid = self._new_id("fr", "frontiers", "frontier_id")
            self._conn.execute(
                """
                INSERT INTO frontiers (
                    frontier_id, goal, axes_json, constraints_json,
                    current_ring, seen_urls_json, emergent_signals_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 0, '[]', '{}', ?, ?)
                """,
                (fid, goal, _to_json(axes), _to_json(constraints), now, now),
            )
            return fid

    def get_frontier(self, frontier_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM frontiers WHERE frontier_id = ?",
                (frontier_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "frontier_id": str(row["frontier_id"]),
            "goal": str(row["goal"]),
            "axes": json.loads(row["axes_json"]),
            "constraints": json.loads(row["constraints_json"]),
            "current_ring": int(row["current_ring"]),
            "seen_urls": json.loads(row["seen_urls_json"]),
            "emergent_signals": json.loads(row["emergent_signals_json"]),
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def update_frontier(
        self,
        frontier_id: str,
        *,
        current_ring: int,
        seen_urls: Iterable[str],
        emergent_signals: Any,
    ) -> None:
        now = int(time.time())
        dedup_urls = list(dict.fromkeys(seen_urls))
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                UPDATE frontiers
                SET current_ring = ?,
                    seen_urls_json = ?,
                    emergent_signals_json = ?,
                    updated_at = ?
                WHERE frontier_id = ?
                """,
                (
                    int(current_ring),
                    _to_json(dedup_urls),
                    _to_json(emergent_signals),
                    now,
                    frontier_id,
                ),
            )
            if cur.rowcount == 0:
                raise PrismError(ErrorCode.NOT_FOUND, f"Frontier not found: {frontier_id}")

    def record_frontier_query(
        self,
        frontier_id: str,
        *,
        ring: int,
        query_text: str,
        query_embedding: np.ndarray | bytes | Sequence[float] | None,
        providers: Sequence[str],
        hit_count: int,
    ) -> None:
        now = int(time.time())
        emb_blob = _pack_embedding(query_embedding)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO frontier_queries (
                    frontier_id, ring, query_text, query_embedding,
                    providers_json, hit_count, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    frontier_id,
                    int(ring),
                    query_text,
                    emb_blob,
                    _to_json(list(providers)),
                    int(hit_count),
                    now,
                ),
            )

    def list_frontier_queries(self, frontier_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, frontier_id, ring, query_text, query_embedding,
                       providers_json, hit_count, executed_at
                FROM frontier_queries
                WHERE frontier_id = ?
                ORDER BY id ASC
                """,
                (frontier_id,),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "frontier_id": str(r["frontier_id"]),
                "ring": int(r["ring"]),
                "query_text": str(r["query_text"]),
                "query_embedding": _unpack_embedding(r["query_embedding"]),
                "providers": json.loads(r["providers_json"]),
                "hit_count": int(r["hit_count"]),
                "executed_at": int(r["executed_at"]),
            }
            for r in rows
        ]

    # --- Evidence Bundles ---

    @contextmanager
    def expansion_lease(self, frontier_id: str):
        """Claim an expansion across processes without keeping SQLite locked during I/O."""
        token = uuid.uuid4().hex
        now = int(time.time())
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not self._conn.execute(
                "SELECT 1 FROM frontiers WHERE frontier_id=?", (frontier_id,)
            ).fetchone():
                raise PrismError(ErrorCode.NOT_FOUND, "Frontier not found", hint=HANDLE_HINT)
            claimed = self._conn.execute(
                "INSERT INTO frontier_leases VALUES (?, ?, ?) ON CONFLICT(frontier_id) "
                "DO UPDATE SET token=excluded.token, expires_at=excluded.expires_at "
                "WHERE frontier_leases.expires_at <= ?",
                (frontier_id, token, now + 90, now),
            )
            if not claimed.rowcount:
                raise PrismError(
                    ErrorCode.BAD_INPUT, "This frontier already has an expansion in progress"
                )
        try:
            yield
        finally:
            with self._lock, self._conn:
                self._conn.execute(
                    "DELETE FROM frontier_leases WHERE frontier_id=? AND token=?",
                    (frontier_id, token),
                )

    def latest_frontier_evidence(self, frontier_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT evidence_id FROM evidence_bundles WHERE frontier_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (frontier_id,),
            ).fetchone()
            return self.get_evidence(row[0]) if row else None

    def commit_frontier_ring(
        self,
        frontier_id: str,
        *,
        ring: int,
        seen_urls: Iterable[str],
        emergent_signals: Any,
        query_records: Sequence[dict[str, Any]],
        constraints: dict[str, Any],
        tool_name: str,
        payload: dict[str, Any],
    ) -> str:
        """Publish the query history, frontier state and evidence as one SQLite transaction."""
        now = int(time.time())
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT current_ring FROM frontiers WHERE frontier_id = ?", (frontier_id,)
            ).fetchone()
            if row is None:
                raise PrismError(ErrorCode.NOT_FOUND, "Frontier no longer exists")
            has_evidence = self._conn.execute(
                "SELECT 1 FROM evidence_bundles WHERE frontier_id = ? LIMIT 1", (frontier_id,)
            ).fetchone()
            if not (
                row[0] == ring - 1 and has_evidence or row[0] == ring == 0 and not has_evidence
            ):
                raise PrismError(
                    ErrorCode.BAD_INPUT, "Frontier changed during this search. Retry expansion."
                )
            self._conn.executemany(
                "INSERT INTO frontier_queries (frontier_id, ring, query_text, query_embedding, "
                "providers_json, hit_count, executed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        frontier_id,
                        ring,
                        q["query_text"],
                        _pack_embedding(q["query_embedding"]),
                        _to_json(q["providers"]),
                        q["hit_count"],
                        now,
                    )
                    for q in query_records
                ],
            )
            self._conn.execute(
                "UPDATE frontiers SET current_ring=?, seen_urls_json=?, emergent_signals_json=?, "
                "constraints_json=?, updated_at=? WHERE frontier_id=?",
                (
                    ring,
                    _to_json(list(dict.fromkeys(seen_urls))),
                    _to_json(emergent_signals),
                    _to_json(constraints),
                    now,
                    frontier_id,
                ),
            )
            evidence_id = self._new_id("ev", "evidence_bundles", "evidence_id")
            self._conn.execute(
                "INSERT INTO evidence_bundles (evidence_id, frontier_id, tool_name, payload_json, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    evidence_id,
                    frontier_id,
                    tool_name,
                    _to_json({**payload, "evidence_id": evidence_id}),
                    now,
                ),
            )
            return evidence_id

    def save_evidence(
        self,
        *,
        tool_name: str,
        payload: Any,
        frontier_id: str | None = None,
    ) -> str:
        now = int(time.time())
        with self._lock, self._conn:
            ev_id = self._new_id("ev", "evidence_bundles", "evidence_id")
            self._conn.execute(
                """
                INSERT INTO evidence_bundles (evidence_id, frontier_id, tool_name, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ev_id, frontier_id, tool_name, _to_json(payload), now),
            )
            return ev_id

    def get_evidence(self, evidence_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM evidence_bundles WHERE evidence_id = ?",
                (evidence_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "evidence_id": str(row["evidence_id"]),
            "frontier_id": row["frontier_id"],
            "tool_name": str(row["tool_name"]),
            "payload": json.loads(row["payload_json"]),
            "created_at": int(row["created_at"]),
        }

    # --- Provider Circuit Breaker / Health ---

    def is_benched(self, provider: str, *, now_ts: int | None = None) -> bool:
        now = int(time.time()) if now_ts is None else int(now_ts)
        with self._lock:
            row = self._conn.execute(
                "SELECT benched_until FROM provider_health WHERE provider = ?",
                (provider,),
            ).fetchone()
        return bool(row is not None and int(row["benched_until"]) > now)

    def record_success(self, provider: str, *, now_ts: int | None = None) -> None:
        now = int(time.time()) if now_ts is None else int(now_ts)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO provider_health (
                    provider, consecutive_failures, total_successes, total_failures,
                    last_error_code, last_failure_at, last_success_at, benched_until
                ) VALUES (?, 0, 1, 0, NULL, NULL, ?, 0)
                ON CONFLICT(provider) DO UPDATE SET
                    consecutive_failures = 0,
                    total_successes = total_successes + 1,
                    last_success_at = excluded.last_success_at,
                    benched_until = CASE
                        WHEN last_error_code = 'RATE_LIMITED' AND benched_until > excluded.last_success_at
                        THEN benched_until ELSE 0 END
                """,
                (provider, now),
            )

    def record_failure(
        self,
        provider: str,
        error_code: str,
        *,
        bench_until_utc_midnight: bool = False,
        retry_after_s: int | None = None,
        now_ts: int | None = None,
    ) -> None:
        now = int(time.time()) if now_ts is None else int(now_ts)
        err_str = str(error_code)

        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT consecutive_failures, benched_until FROM provider_health WHERE provider = ?",
                (provider,),
            ).fetchone()
            prev_failures = int(row["consecutive_failures"]) if row is not None else 0
            prev_benched = int(row["benched_until"]) if row is not None else 0
            new_failures = prev_failures + 1

            benched_until = prev_benched if prev_benched > now else 0
            if bench_until_utc_midnight:
                benched_until = max(benched_until, _next_utc_midnight_ts(now))
            elif retry_after_s is not None and retry_after_s > 0:
                benched_until = max(benched_until, now + int(retry_after_s))
            elif err_str == ErrorCode.RATE_LIMITED.value:
                backoff = min(1800, 60 * (2 ** min(new_failures - 1, 5)))
                benched_until = max(benched_until, now + backoff)
            elif new_failures >= 3:
                backoff = min(1800, 60 * (2 ** min(new_failures - 3, 5)))
                benched_until = max(benched_until, now + backoff)

            self._conn.execute(
                """
                INSERT INTO provider_health (
                    provider, consecutive_failures, total_successes, total_failures,
                    last_error_code, last_failure_at, last_success_at, benched_until
                ) VALUES (?, ?, 0, 1, ?, ?, NULL, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    consecutive_failures = excluded.consecutive_failures,
                    total_failures = total_failures + 1,
                    last_error_code = excluded.last_error_code,
                    last_failure_at = excluded.last_failure_at,
                    benched_until = excluded.benched_until
                """,
                (provider, new_failures, err_str, now, benched_until),
            )

    # --- Maintenance, LRU Pruning & Stats ---

    def _used_bytes(self) -> int:
        page_count = int(self._conn.execute("PRAGMA page_count;").fetchone()[0])
        freelist_count = int(self._conn.execute("PRAGMA freelist_count;").fetchone()[0])
        page_size = int(self._conn.execute("PRAGMA page_size;").fetchone()[0])
        return max(0, (page_count - freelist_count) * page_size)

    def _disk_size_bytes(self) -> int:
        if self.ephemeral or self.db_path is None:
            return self._used_bytes()
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            if p.exists():
                total += p.stat().st_size
        return total

    def _delete_documents(self, urls: list[str]) -> int:
        if not urls:
            return 0
        placeholders = ",".join("?" for _ in urls)
        self._conn.execute(f"DELETE FROM chunks_fts WHERE url IN ({placeholders})", urls)
        cur = self._conn.execute(f"DELETE FROM documents WHERE url IN ({placeholders})", urls)
        return int(cur.rowcount)

    def prune_if_needed(self, *, now_ts: int | None = None) -> int:
        """Prune expired and oldest-LRU documents/evidence when store exceeds max_cache_mb."""
        limit_bytes = self.max_cache_mb * 1024 * 1024
        target_bytes = int(limit_bytes * 0.8)
        now = int(time.time()) if now_ts is None else int(now_ts)
        pruned = 0

        with self._lock:
            if self._used_bytes() <= limit_bytes:
                return 0

            # Step 1: Drop already-expired documents first
            with self._conn:
                expired_rows = self._conn.execute(
                    "SELECT url FROM documents WHERE expires_at <= ?",
                    (now,),
                ).fetchall()
                if expired_rows:
                    pruned += self._delete_documents([str(r["url"]) for r in expired_rows])
                    self._conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")

            # Step 2: LRU evict oldest accessed documents, then oldest evidence bundles
            while self._used_bytes() > target_bytes:
                doc_count = int(self._conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
                if doc_count > 0:
                    batch_size = max(1, doc_count // 5)
                    old_docs = self._conn.execute(
                        """
                        SELECT url FROM documents
                        ORDER BY accessed_at ASC, fetched_at ASC, rowid ASC
                        LIMIT ?
                        """,
                        (batch_size,),
                    ).fetchall()
                    with self._conn:
                        pruned += self._delete_documents([str(r["url"]) for r in old_docs])
                        self._conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
                    continue

                ev_count = int(
                    self._conn.execute("SELECT COUNT(*) FROM evidence_bundles").fetchone()[0]
                )
                if ev_count > 0:
                    batch_size = max(1, ev_count // 5)
                    old_ev = self._conn.execute(
                        """
                        SELECT evidence_id FROM evidence_bundles
                        ORDER BY created_at ASC, rowid ASC
                        LIMIT ?
                        """,
                        (batch_size,),
                    ).fetchall()
                    ids = [str(r["evidence_id"]) for r in old_ev]
                    placeholders = ",".join("?" for _ in ids)
                    with self._conn:
                        cur = self._conn.execute(
                            f"DELETE FROM evidence_bundles WHERE evidence_id IN ({placeholders})",
                            ids,
                        )
                        pruned += int(cur.rowcount)
                    continue

                # A long-running CLI can accumulate query vectors and seen-URL lists
                # even after their evidence bundles have been evicted.
                with self._conn:
                    removed = self._conn.execute(
                        "DELETE FROM frontiers WHERE frontier_id IN ("
                        "SELECT f.frontier_id FROM frontiers f "
                        "WHERE NOT EXISTS (SELECT 1 FROM frontier_leases l "
                        "WHERE l.frontier_id=f.frontier_id AND l.expires_at > ?) "
                        "ORDER BY f.updated_at, f.rowid LIMIT 32)",
                        (now,),
                    ).rowcount
                pruned += removed
                if not removed:
                    break

            if pruned > 0 and not self.ephemeral:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                self._conn.execute("VACUUM;")

        return pruned

    def clear_cache(self) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute("DELETE FROM chunks_fts")
                self._conn.execute("DELETE FROM chunks")
                self._conn.execute("DELETE FROM documents")
                self._conn.execute("DELETE FROM frontier_queries")
                self._conn.execute("DELETE FROM frontiers")
                self._conn.execute("DELETE FROM evidence_bundles")
                self._conn.execute("DELETE FROM provider_health")
            if not self.ephemeral:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                self._conn.execute("VACUUM;")

    def stats(self) -> dict[str, Any]:
        now = int(time.time())
        with self._lock:
            docs = int(self._conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
            chunks = int(self._conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            frontiers = int(self._conn.execute("SELECT COUNT(*) FROM frontiers").fetchone()[0])
            fq = int(self._conn.execute("SELECT COUNT(*) FROM frontier_queries").fetchone()[0])
            ev = int(self._conn.execute("SELECT COUNT(*) FROM evidence_bundles").fetchone()[0])
            prov_total = int(
                self._conn.execute("SELECT COUNT(*) FROM provider_health").fetchone()[0]
            )
            prov_benched = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM provider_health WHERE benched_until > ?",
                    (now,),
                ).fetchone()[0]
            )
            size_bytes = self._disk_size_bytes()

        return {
            "ephemeral": self.ephemeral,
            "db_path": ":memory:" if self.ephemeral else str(self.db_path),
            "documents": docs,
            "chunks": chunks,
            "frontiers": frontiers,
            "frontier_queries": fq,
            "evidence_bundles": ev,
            "providers_tracked": prov_total,
            "providers_benched": prov_benched,
            "db_size_bytes": size_bytes,
            "max_cache_mb": self.max_cache_mb,
        }
