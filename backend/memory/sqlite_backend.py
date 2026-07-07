"""Persistent memory backend using SQLite.

Stores conversation nodes, facts, goals, and skill metadata.
Used by Commander and API routes for long-term recall.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Iterator

from backend.storage.failure_pattern_store import SQLiteFailurePatternStore
from backend.storage.profile_store import SQLiteProfileStore
from backend.storage.session_store import SQLiteSessionStore
from backend.storage.trace_store import SQLiteTraceStore


logger = logging.getLogger(__name__)


@dataclass
class MemoryNode:
    """A single memory node stored in SQLite."""

    id: int | None
    content: str
    node_type: str  # conversation | autonomy_learning | fact | goal | skill | system
    metadata_json: str  # JSON-serialized metadata
    summary: str
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["metadata"] = json.loads(d.pop("metadata_json"))
        return d

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "MemoryNode":
        return cls(
            id=row["id"],
            content=row["content"],
            node_type=row["node_type"],
            metadata_json=row["metadata_json"],
            summary=row["summary"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


class SQLiteMemoryBackend:
    """Thin wrapper that delegates to :class:`SQLiteBackend`.

    Preserves the legacy public API used by older memory callers
    while sharing the richer ``memory_nodes`` schema from ``SQLiteBackend``.
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            from backend.config import PROJECT_ROOT

            db_path = Path(PROJECT_ROOT) / "data" / "memory.db"
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # Delegate all storage to the richer backend
        self._backend = SQLiteBackend(self.db_path)
        # Ensure legacy flat nodes table still exists for any old data
        self._ensure_tables()

    # -- internal helpers -------------------------------------------------

    def _ensure_tables(self) -> None:
        """Create the legacy ``nodes`` table if it does not already exist."""
        with self._backend.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS nodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT,
                    node_type TEXT,
                    metadata_json TEXT DEFAULT '{}',
                    summary TEXT,
                    created_at REAL,
                    updated_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_nodes_type ON nodes(node_type);
                CREATE INDEX IF NOT EXISTS idx_nodes_created ON nodes(created_at);
                """
            )

    @staticmethod
    def _to_flat_format(record: dict[str, Any] | None) -> dict[str, Any] | None:
        """Convert a ``memory_nodes`` record to the legacy flat dict shape.

        The returned dict mirrors the old ``MemoryNode.to_dict()`` output::

            {id, content, node_type, metadata, summary, created_at, updated_at,
             last_recalled_at, recall_count, archived}

        Embeddings are intentionally dropped — they're huge (256+ floats)
        and useless to the client.  The curator / search paths use them
        server-side; the API only exposes counts and timestamps.
        """
        if record is None:
            return None
        metadata = record.get("metadata")
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except (TypeError, json.JSONDecodeError):
                metadata = {}
        elif metadata is None:
            metadata = {}
        return {
            "id": record.get("id"),
            "content": record.get("content", ""),
            "node_type": record.get("type", ""),
            "metadata": metadata,
            "summary": record.get("summary", ""),
            "created_at": record.get("created_at", 0.0),
            "updated_at": record.get("updated_at", 0.0),
            "last_recalled_at": record.get("last_recalled_at", 0.0),
            "recall_count": record.get("recall_count", 0),
            "archived": bool(record.get("archived", 0)),
        }

    # -- Write ------------------------------------------------------------

    def add_node(
        self,
        content: str,
        node_type: str = "conversation",
        metadata: dict[str, Any] | None = None,
        summary: str = "",
        created_at: float | None = None,
    ) -> dict[str, Any]:
        """Insert a new memory node.  Returns the created node in flat format."""
        result = self._backend.insert_memory_node(
            content=content,
            node_type=node_type,
            metadata=metadata,
            summary=summary or content[:120],
        )
        return self._to_flat_format(result) or {}

    def get_node(self, node_id: int | str) -> dict[str, Any] | None:
        return self._to_flat_format(self._backend.get_memory_node(node_id))

    def update_node(self, node_id: int | str, **fields: Any) -> dict[str, Any] | None:
        """Update specified fields on a node, mapping legacy field names."""
        changes: dict[str, Any] = {}
        for key in ("content", "summary"):
            if key in fields:
                changes[key] = fields[key]
        if "node_type" in fields:
            changes["type"] = fields["node_type"]
        if "metadata" in fields:
            changes["metadata"] = fields["metadata"]
        if not changes:
            return self.get_node(node_id)
        result = self._backend.update_memory_node(node_id, **changes)
        return self._to_flat_format(result)

    def delete_node(self, node_id: int | str) -> bool:
        return self._backend.delete_memory_node(node_id)

    # -- Search -----------------------------------------------------------

    def search(
        self,
        query: str,
        limit: int = 8,
        node_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Keyword + recency search.  Returns most recent matching nodes.

        ``LIKE`` on SQLite is case-insensitive only for ASCII by default;
        any byte > 127 (CJK, accents) makes it case-sensitive — which
        silently lost most of our matches.  Lowercase both sides so
        ``"hermes"`` finds ``"Hermes"`` and ``"PyTHon"`` finds ``"python"``.
        """
        query = (query or "").strip().lower()
        with self._backend.connect() as conn:
            if node_types:
                placeholders = ", ".join("?" * len(node_types))
                sql = (
                    f"SELECT * FROM memory_nodes"
                    f" WHERE (LOWER(content) LIKE ? OR LOWER(summary) LIKE ?"
                    f" OR LOWER(path) LIKE ? OR LOWER(metadata) LIKE ?)"
                    f" AND type IN ({placeholders})"
                    f" ORDER BY updated_at DESC LIMIT ?"
                )
                like = f"%{query}%"
                params: tuple = (like, like, like, like, *node_types, limit)
            else:
                sql = (
                    "SELECT * FROM memory_nodes"
                    " WHERE LOWER(content) LIKE ? OR LOWER(summary) LIKE ?"
                    " OR LOWER(path) LIKE ? OR LOWER(metadata) LIKE ?"
                    " ORDER BY updated_at DESC LIMIT ?"
                )
                like = f"%{query}%"
                params = (like, like, like, like, limit)
            rows = conn.execute(sql, params).fetchall()
        return [self._to_flat_format(dict(r)) for r in rows]

    def list_recent(
        self, limit: int = 20, node_types: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Return the most recent memory nodes."""
        if node_types:
            with self._backend.connect() as conn:
                placeholders = ", ".join("?" * len(node_types))
                rows = conn.execute(
                    f"SELECT * FROM memory_nodes WHERE type IN ({placeholders})"
                    f" ORDER BY updated_at DESC LIMIT ?",
                    (*node_types, limit),
                ).fetchall()
            return [self._to_flat_format(dict(r)) for r in rows]
        results = self._backend.list_memory_nodes(limit=limit)
        return [self._to_flat_format(r) for r in results]

    def get_context_window(self, before_ts: float, limit: int = 30) -> list[dict[str, Any]]:
        """Get recent nodes before a given timestamp for context building."""
        with self._backend.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_nodes WHERE created_at < ? ORDER BY created_at DESC LIMIT ?",
                (before_ts, limit),
            ).fetchall()
        return [self._to_flat_format(dict(r)) for r in rows]

    def count(self, node_type: str | None = None) -> int:
        with self._backend.connect() as conn:
            if node_type:
                row = conn.execute(
                    "SELECT COUNT(*) as c FROM memory_nodes WHERE type = ?", (node_type,)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) as c FROM memory_nodes").fetchone()
        return row["c"] if row else 0

    def iter_nodes(
        self, node_type: str | None = None, batch_size: int = 100
    ) -> Iterator[dict[str, Any]]:
        """Yield all nodes, optionally filtered by type.  For batch processing."""
        offset = 0
        while True:
            with self._backend.connect() as conn:
                if node_type:
                    rows = conn.execute(
                        "SELECT * FROM memory_nodes WHERE type = ?"
                        " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                        (node_type, batch_size, offset),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memory_nodes ORDER BY created_at DESC LIMIT ? OFFSET ?",
                        (batch_size, offset),
                    ).fetchall()
            if not rows:
                break
            for row in rows:
                yield self._to_flat_format(dict(row))
            if len(rows) < batch_size:
                break
            offset += batch_size

    # -- Maintenance ------------------------------------------------------

    def prune(self, keep_count: int = 5000) -> int:
        """Remove oldest nodes beyond *keep_count*.  Returns count removed."""
        total = self.count()
        if total <= keep_count:
            return 0
        to_remove = total - keep_count
        with self._backend.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM memory_nodes ORDER BY created_at ASC LIMIT ?",
                (to_remove,),
            ).fetchall()
            for row in rows:
                conn.execute("DELETE FROM memory_nodes WHERE id = ?", (row["id"],))
        return len(rows)


# ── Legacy compatibility shim ────────────────────────────────────────────────
# Existing code (MemoryTree, tests) expects `SQLiteBackend` with methods like
# `insert_memory_node`, `update_memory_node`, `delete_memory_node`, etc.


class SQLiteBackend:
    """Compatibility backend for the main YourAgent runtime tables."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            from backend.config import PROJECT_ROOT

            db_path = Path(PROJECT_ROOT) / "data" / "sqlite" / "agent.db"
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = path
        self._failure_pattern_store = SQLiteFailurePatternStore(self.connect)
        self._profile_store = SQLiteProfileStore(self.connect)
        self._session_store = SQLiteSessionStore(self.connect)
        self._trace_store = SQLiteTraceStore(self.connect)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_nodes (
                    id TEXT PRIMARY KEY,
                    parent_id TEXT,
                    path TEXT,
                    type TEXT NOT NULL,
                    content TEXT NOT NULL,
                    summary TEXT,
                    embedding TEXT,
                    metadata TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_recalled_at REAL DEFAULT 0,
                    recall_count INTEGER DEFAULT 0,
                    archived INTEGER DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_memory_parent ON memory_nodes(parent_id);
                CREATE INDEX IF NOT EXISTS idx_memory_type ON memory_nodes(type);
                -- Microtasks: concrete, falsifiable units the autonomy
                -- engine actually runs.  Replaces the old abstract goals
                -- table.  Each row encodes (source, target, verification)
                -- so a tick has a single bound task and an unambiguous
                -- pass/fail signal.  See backend/autonomy/microtask.py.
                CREATE TABLE IF NOT EXISTS microtasks (
                    id TEXT PRIMARY KEY,
                    source_type TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    target_file TEXT NOT NULL,
                    verifiable_by TEXT NOT NULL,
                    acceptance TEXT NOT NULL,
                    error_hash TEXT NOT NULL,
                    error_message TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    last_run_id TEXT,
                    last_test_status TEXT,
                    last_test_output TEXT,
                    branch_name TEXT,
                    worktree_path TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_microtasks_status ON microtasks(status);
                CREATE INDEX IF NOT EXISTS idx_microtasks_priority ON microtasks(priority);
                CREATE INDEX IF NOT EXISTS idx_microtasks_updated ON microtasks(updated_at);

                -- Microtask tick history: durable proof of what each runner
                -- cycle did.  Runtime counters are useful for live UI, but
                -- this table survives reloads and supports impact metrics.
                CREATE TABLE IF NOT EXISTS microtask_ticks (
                    id TEXT PRIMARY KEY,
                    task_id TEXT,
                    action TEXT NOT NULL,
                    detail TEXT,
                    test_status TEXT,
                    branch TEXT,
                    sha TEXT,
                    elapsed_ms REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_microtask_ticks_created ON microtask_ticks(created_at);
                CREATE INDEX IF NOT EXISTS idx_microtask_ticks_task ON microtask_ticks(task_id);
                CREATE INDEX IF NOT EXISTS idx_microtask_ticks_action ON microtask_ticks(action);
                """
            )
            SQLiteFailurePatternStore.ensure_schema(conn)
            SQLiteProfileStore.ensure_schema(conn)
            SQLiteSessionStore.ensure_schema(conn)
            # Migration: add recall/archived columns to memory_nodes
            self._migrate_memory_nodes(conn)
            SQLiteTraceStore.ensure_schema(conn)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memory_archived ON memory_nodes(archived)")

    def _migrate_memory_nodes(self, conn: sqlite3.Connection) -> None:
        """Add curator columns to memory_nodes if they don't exist."""
        cursor = conn.execute("PRAGMA table_info(memory_nodes)")
        existing = {row[1] for row in cursor.fetchall()}
        migrations = [
            ("last_recalled_at", "REAL DEFAULT 0"),
            ("recall_count", "INTEGER DEFAULT 0"),
            ("archived", "INTEGER DEFAULT 0"),
        ]
        for col_name, col_type in migrations:
            if col_name not in existing:
                try:
                    conn.execute(f"ALTER TABLE memory_nodes ADD COLUMN {col_name} {col_type}")
                except Exception:
                    pass  # Column may already exist from concurrent migration

    def bump_recall(self, node_ids: list[str]) -> None:
        """Mark a list of node IDs as just recalled (used by search results).

        Curator uses last_recalled_at to decide which memories are still
        useful and which have decayed into oblivion.
        """
        if not node_ids:
            return
        now = time.time()
        with self.connect() as conn:
            conn.executemany(
                "UPDATE memory_nodes SET last_recalled_at=?, recall_count=recall_count+1 WHERE id=?",
                [(now, str(nid)) for nid in node_ids],
            )

    def mark_archived(self, node_ids: list[str], archived: bool = True) -> int:
        """Mark nodes as archived (or un-archived). Returns affected count."""
        if not node_ids:
            return 0
        flag = 1 if archived else 0
        with self.connect() as conn:
            conn.executemany(
                "UPDATE memory_nodes SET archived=? WHERE id=?",
                [(flag, str(nid)) for nid in node_ids],
            )
        return len(node_ids)

    def delete_archived_older_than(self, cutoff_ts: float) -> int:
        """Permanently delete archived nodes whose updated_at is older than cutoff."""
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM memory_nodes WHERE archived=1 AND updated_at < ?",
                (cutoff_ts,),
            )
        return cur.rowcount

    def find_decayed(
        self,
        older_than_seconds: float,
        keep_types: tuple[str, ...] = (),
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Find non-archived, non-recalled nodes older than the threshold.

        Returns nodes that look like candidates for archival. Excludes
        protected node types (knowledge, fact, review, summary, etc.)
        so we never lose long-term knowledge.
        """
        cutoff = time.time() - older_than_seconds
        placeholders = ""
        params: list[Any] = [cutoff, cutoff]
        if keep_types:
            placeholders = f" AND type NOT IN ({', '.join('?' * len(keep_types))})"
            params.extend(keep_types)
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM memory_nodes
                WHERE archived=0
                  AND (last_recalled_at = 0 OR last_recalled_at < ?)
                  AND updated_at < ?
                  {placeholders}
                ORDER BY updated_at ASC LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def list_archived(self, limit: int = 100) -> list[dict[str, Any]]:
        """List currently archived nodes (for inspection / undo).

        Output mirrors the rest of the memory API: ``node_type`` (not
        ``type``), ``metadata`` already JSON-decoded, and embeddings
        stripped — they're huge (256+ floats) and useless to the client.
        """
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_nodes WHERE archived=1 ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()

        def _normalize(rec: dict[str, Any]) -> dict[str, Any]:
            metadata = rec.get("metadata")
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except (TypeError, json.JSONDecodeError):
                    metadata = {}
            elif metadata is None:
                metadata = {}
            return {
                "id": rec.get("id"),
                "content": rec.get("content", ""),
                "node_type": rec.get("type", ""),
                "metadata": metadata,
                "summary": rec.get("summary", ""),
                "created_at": rec.get("created_at", 0.0),
                "updated_at": rec.get("updated_at", 0.0),
                "last_recalled_at": rec.get("last_recalled_at", 0.0),
                "recall_count": rec.get("recall_count", 0),
                "archived": bool(rec.get("archived", 0)),
            }

        return [_normalize(dict(r)) for r in rows]

    def find_similar_pairs(
        self,
        similarity_threshold: float = 0.85,
        max_nodes: int = 500,
    ) -> list[tuple[dict[str, Any], dict[str, Any], float]]:
        """Find near-duplicate node pairs by content overlap (Jaccard + length).

        This is a SQL-side heuristic — exact text match or very high token
        overlap. It's intentionally conservative (high threshold) so we
        don't accidentally merge distinct memories.  Curator then validates
        the pair via embedding cosine before merging.
        """
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, content, summary, type, updated_at
                FROM memory_nodes
                WHERE archived=0 AND length(content) > 0
                ORDER BY updated_at DESC LIMIT ?
                """,
                (max_nodes,),
            ).fetchall()

        def tokens(text: str) -> set[str]:
            # CJK has no spaces; treat each character as its own token. Latin
            # words are matched as runs of word characters.
            import re
            cjk = re.findall(r"[\u4e00-\u9fff]", text or "")
            latin = re.findall(r"[a-zA-Z0-9]+", (text or "").lower())
            return set(cjk) | set(latin)

        tokenized = [
            (r, tokens((r["content"] or "") + " " + (r["summary"] or "")))
            for r in rows
        ]
        # Drop very short token sets (won't be useful for Jaccard)
        tokenized = [(r, t) for r, t in tokenized if len(t) >= 3]
        pairs: list[tuple[dict[str, Any], dict[str, Any], float]] = []
        for i in range(len(tokenized)):
            ri, ti = tokenized[i]
            for j in range(i + 1, len(tokenized)):
                rj, tj = tokenized[j]
                # Same type is a soft precondition — different types are usually
                # different things even if characters overlap.
                if ri["type"] != rj["type"]:
                    continue
                inter = len(ti & tj)
                if inter == 0:
                    continue
                union = len(ti | tj)
                if union == 0:
                    continue
                jaccard = inter / union
                if jaccard >= similarity_threshold:
                    pairs.append((dict(ri), dict(rj), jaccard))
                    if len(pairs) >= 200:
                        return pairs
        return pairs

    def insert_memory_node(
        self,
        content: str,
        node_type: str = "knowledge",
        parent_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        summary: str | None = None,
        embedding: list[float] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        node_id = uuid.uuid4().hex
        parent_path = self._parent_path(parent_id)
        path = f"{parent_path.rstrip('/')}/{node_type}/{node_id}" if parent_path else f"/{node_type}/{node_id}"
        record = {
            "id": node_id,
            "parent_id": parent_id,
            "path": path,
            "type": node_type,
            "content": content,
            "summary": summary or content[:180],
            "embedding": embedding,
            "metadata": metadata or {},
            "created_at": now,
            "updated_at": now,
            "last_recalled_at": 0.0,
            "recall_count": 0,
            "archived": 0,
        }
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO memory_nodes
                (id, parent_id, path, type, content, summary, embedding, metadata,
                 created_at, updated_at, last_recalled_at, recall_count, archived)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["id"],
                    record["parent_id"],
                    record["path"],
                    record["type"],
                    record["content"],
                    record["summary"],
                    json.dumps(embedding, ensure_ascii=False) if embedding is not None else None,
                    json.dumps(record["metadata"], ensure_ascii=False),
                    record["created_at"],
                    record["updated_at"],
                    record["last_recalled_at"],
                    record["recall_count"],
                    record["archived"],
                ),
            )
        return record

    def update_memory_node(self, node_id: str | int, **changes: Any) -> dict[str, Any] | None:
        allowed = {"content", "summary", "parent_id", "type", "metadata", "embedding"}
        updates = {key: value for key, value in changes.items() if key in allowed}
        if not updates:
            return self.get_memory_node(node_id)
        updates["updated_at"] = time.time()
        assignments = ", ".join(f"{key}=?" for key in updates)
        values = [
            json.dumps(value, ensure_ascii=False) if key in {"metadata", "embedding"} and value is not None else value
            for key, value in updates.items()
        ]
        with self.connect() as conn:
            conn.execute(f"UPDATE memory_nodes SET {assignments} WHERE id=?", [*values, str(node_id)])
        return self.get_memory_node(node_id)

    def delete_memory_node(self, node_id: str | int) -> bool:
        with self.connect() as conn:
            conn.execute("UPDATE memory_nodes SET parent_id=NULL, updated_at=? WHERE parent_id=?", (time.time(), str(node_id)))
            cur = conn.execute("DELETE FROM memory_nodes WHERE id=?", (str(node_id),))
        return cur.rowcount > 0

    def get_memory_node(self, node_id: str | int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM memory_nodes WHERE id=?", (str(node_id),)).fetchone()
        return self._decode_memory_row(row) if row else None

    def list_memory_nodes(
        self,
        limit: int = 100,
        offset: int = 0,
        node_type: str | None = None,
        parent_id: str | None = None,
        include_embedding: bool = False,
    ) -> list[dict[str, Any]]:
        """List memory nodes, newest first.

        Embeddings are 256+ floats each — including them in the default
        response is the #1 reason this endpoint was slow (and bloated
        the API payload).  Callers that need the vector (vector store
        search, reindexing) opt in via ``include_embedding=True``.

        Output is normalized so ``type`` from the SQL row becomes
        ``node_type`` in the dict — matching the rest of the memory API.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if node_type is not None:
            clauses.append("type=?")
            params.append(node_type)
        if parent_id is not None:
            clauses.append("parent_id=?")
            params.append(parent_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cols = "*" if include_embedding else (
            "id, parent_id, path, type, content, summary, metadata, "
            "created_at, updated_at, last_recalled_at, recall_count, archived"
        )
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM memory_nodes {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = self._decode_memory_row(row)
            # Normalize: SQL column 'type' → public field 'node_type'.
            if "type" in item and "node_type" not in item:
                item["node_type"] = item.pop("type")
            if not include_embedding:
                item.pop("embedding", None)
            out.append(item)
        return out

    def count(self, node_type: str | None = None) -> int:
        """Count memory nodes, optionally filtered by type.

        Used by the curator and memory APIs that need a quick size snapshot.
        """
        with self.connect() as conn:
            if node_type:
                row = conn.execute(
                    "SELECT COUNT(*) as c FROM memory_nodes WHERE type=?",
                    (node_type,),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) as c FROM memory_nodes").fetchone()
        return row["c"] if row else 0

    def search_memory_nodes(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        query = (query or "").strip().lower()
        with self.connect() as conn:
            if not query:
                rows = conn.execute("SELECT * FROM memory_nodes ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
            else:
                like = f"%{query}%"
                rows = conn.execute(
                    """
                    SELECT * FROM memory_nodes
                    WHERE LOWER(content) LIKE ? OR LOWER(summary) LIKE ?
                       OR LOWER(path) LIKE ? OR LOWER(metadata) LIKE ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (like, like, like, like, limit),
                ).fetchall()
        return [self._decode_memory_row(row) for row in rows]

    def search_memory_nodes_by_keywords(
        self, keywords: list[str], limit: int = 50
    ) -> list[dict[str, Any]]:
        """Search memory nodes matching ANY of the given keywords.

        Used by VectorStore for keyword-based pre-filtering before
        vector similarity computation.  Each keyword is matched with
        LIKE against *content*, *summary*, and *path*.
        """
        if not keywords:
            return []
        conditions: list[str] = []
        params: list[Any] = []
        for kw in keywords:
            # Same case-insensitive treatment as ``search_memory_nodes``.
            like = f"%{kw.lower()}%"
            conditions.append(
                "(LOWER(content) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(path) LIKE ?)"
            )
            params.extend([like, like, like])
        where_clause = " OR ".join(conditions)
        sql = (
            f"SELECT DISTINCT * FROM memory_nodes "
            f"WHERE {where_clause} "
            f"ORDER BY updated_at DESC LIMIT ?"
        )
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._decode_memory_row(row) for row in rows]

    def memory_tree(self, root_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if root_id:
                rows = conn.execute(
                    """
                    SELECT * FROM memory_nodes
                    WHERE id=? OR path LIKE (SELECT path || '/%' FROM memory_nodes WHERE id=?)
                    ORDER BY path LIMIT ?
                    """,
                    (root_id, root_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM memory_nodes ORDER BY path LIMIT ?", (limit,)).fetchall()
        return [self._decode_memory_row(row) for row in rows]

    # ── Failure Patterns ──────────────────────────────────────────

    def record_failure_pattern(
        self,
        pattern: str,
        tool: str,
        error_signature: str,
        resolution: str = "",
    ) -> str:
        return self._failure_pattern_store.record_failure_pattern(
            pattern,
            tool,
            error_signature,
            resolution=resolution,
        )

    def get_failure_patterns(self, tool: str | None = None, unresolved_only: bool = True, min_occurrences: int = 2) -> list[dict[str, Any]]:
        return self._failure_pattern_store.get_failure_patterns(
            tool=tool,
            unresolved_only=unresolved_only,
            min_occurrences=min_occurrences,
        )

    def resolve_failure_pattern(self, pattern_id: str, resolution: str = "") -> None:
        self._failure_pattern_store.resolve_failure_pattern(pattern_id, resolution=resolution)

    def get_user_profile(self, key: str) -> str | None:
        return self._profile_store.get_user_profile(key)

    def set_user_profile(self, key: str, value: str) -> None:
        self._profile_store.set_user_profile(key, value)

    def search_sessions(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return self._session_store.search_sessions(query, limit=limit)

    def record_conversation_turn(
        self,
        channel: str,
        user_message: str,
        assistant_message: str,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        """Persist a completed user/assistant exchange so search_sessions
        and other downstream consumers (insights, reflection) have history
        beyond the in-memory SessionManager.

        Each turn gets a fresh row id; the caller's ``session_id`` (if any)
        is stored in its own column so multiple turns under the same
        session accumulate instead of colliding on the PK.  Also fans the
        two messages out into ``messages_fts`` for ranked full-text search.
        Returns the row id.
        """
        return self._session_store.record_conversation_turn(
            channel=channel,
            user_message=user_message,
            assistant_message=assistant_message,
            user_id=user_id,
            session_id=session_id,
            metadata=metadata,
        )

    # ── Chat sessions (SessionManager persistence) ────────────────

    def upsert_chat_session(
        self,
        session_id: str,
        *,
        name: str,
        agent_id: str = "main",
        max_context_tokens: int = 200_000,
        metadata: dict[str, Any] | None = None,
        is_active: bool = False,
    ) -> None:
        """Insert or update a chat session row.

        Idempotent — used by SessionManager.create_session and on every
        add_message (`updated_at` bump) so the durable snapshot is always
        a reflection of in-memory state.
        """
        self._session_store.upsert_chat_session(
            session_id,
            name=name,
            agent_id=agent_id,
            max_context_tokens=max_context_tokens,
            metadata=metadata,
            is_active=is_active,
        )

    def append_chat_message(
        self,
        session_id: str,
        *,
        role: str,
        content: str,
        token_count: int = 0,
        metadata: dict[str, Any] | None = None,
        timestamp: float | None = None,
    ) -> None:
        """Append one message to a session.  Bumps the session's
        `updated_at` so list_chat_sessions ordering stays correct."""
        self._session_store.append_chat_message(
            session_id,
            role=role,
            content=content,
            token_count=token_count,
            metadata=metadata,
            timestamp=timestamp,
        )

    def list_chat_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._session_store.list_chat_sessions(limit=limit)

    def get_chat_session(self, session_id: str) -> dict[str, Any] | None:
        return self._session_store.get_chat_session(session_id)

    def get_chat_messages(
        self, session_id: str, limit: int | None = None
    ) -> list[dict[str, Any]]:
        return self._session_store.get_chat_messages(session_id, limit=limit)

    def delete_chat_session(self, session_id: str) -> bool:
        return self._session_store.delete_chat_session(session_id)

    def set_chat_session_active(self, session_id: str | None) -> None:
        """Clear all is_active flags, then set one (or none).  Lets the
        UI ask 'which session was the user last on'."""
        self._session_store.set_chat_session_active(session_id)

    # ── Trace: Agent Runs ─────────────────────────────────────────

    def trace_start_run(self, user_message: str, channel: str = "web", session_id: str | None = None) -> str:
        """Create a new agent run. Returns run_id."""
        return self._trace_store.start_run(user_message, channel, session_id=session_id)

    def trace_finish_run(
        self,
        run_id: str,
        *,
        status: str = "completed",
        final_reply: str = "",
        total_tool_calls: int = 0,
        total_steps: int = 0,
        elapsed_ms: float = 0,
    ) -> None:
        self._trace_store.finish_run(
            run_id,
            status=status,
            final_reply=final_reply,
            total_tool_calls=total_tool_calls,
            total_steps=total_steps,
            elapsed_ms=elapsed_ms,
        )

    def trace_reap_stale_runs(self, max_age_seconds: float = 600.0) -> int:
        """Flip runs stuck in ``running`` past the threshold to ``timeout``."""
        return self._trace_store.reap_stale_runs(max_age_seconds=max_age_seconds)

    # ── Trace: Steps ─────────────────────────────────────────────

    def trace_add_step(
        self,
        run_id: str,
        step_index: int,
        phase: str = "execute",
        summary: str = "",
        tool_calls_count: int = 0,
        elapsed_ms: float = 0,
    ) -> str:
        return self._trace_store.add_step(
            run_id,
            step_index,
            phase=phase,
            summary=summary,
            tool_calls_count=tool_calls_count,
            elapsed_ms=elapsed_ms,
        )

    # ── Trace: Tool Calls ─────────────────────────────────────────

    def trace_add_tool_call(
        self,
        run_id: str,
        tool: str,
        args: dict[str, Any],
        result: Any = None,
        *,
        step_id: str = "",
        ok: bool = True,
        error: str = "",
        elapsed_ms: float = 0,
    ) -> str:
        return self._trace_store.add_tool_call(
            run_id,
            tool,
            args,
            result,
            step_id=step_id,
            ok=ok,
            error=error,
            elapsed_ms=elapsed_ms,
        )

    # ── Trace: Reflections ────────────────────────────────────────

    def trace_add_reflection(
        self,
        run_id: str,
        diagnosis: str,
        *,
        kind: str = "auto",
        trigger: str = "",
        lesson: str = "",
        skill_generated: str = "",
    ) -> str:
        return self._trace_store.add_reflection(
            run_id,
            diagnosis,
            kind=kind,
            trigger=trigger,
            lesson=lesson,
            skill_generated=skill_generated,
        )

    # ── Trace: Queries ────────────────────────────────────────────

    def trace_list_runs(
        self,
        limit: int = 20,
        status: str | None = None,
        session_id: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        """List recent agent runs, optionally filtered.

        ``status``     — exact match (running / completed / failed / …)
        ``session_id`` — exact match, lets the console scope a view to
                         one chat session
        ``q``          — free-text LIKE on ``user_message`` (no FTS
                         because runs are short and the column is plain
                         text; the LIKE index lookup is plenty fast for
                         a few hundred rows)
        """
        return self._trace_store.list_runs(
            limit=limit,
            status=status,
            session_id=session_id,
            q=q,
        )

    def trace_get_run(self, run_id: str) -> dict[str, Any] | None:
        return self._trace_store.get_run(run_id)

    def trace_get_steps(self, run_id: str) -> list[dict[str, Any]]:
        return self._trace_store.get_steps(run_id)

    def trace_get_tool_calls(self, run_id: str) -> list[dict[str, Any]]:
        return self._trace_store.get_tool_calls(run_id)

    def trace_get_reflections(self, run_id: str) -> list[dict[str, Any]]:
        return self._trace_store.get_reflections(run_id)

    def trace_get_full_run(self, run_id: str) -> dict[str, Any] | None:
        """Get run with all nested data (steps, tool_calls, reflections)."""
        return self._trace_store.get_full_run(run_id)

    def _parent_path(self, parent_id: str | None) -> str:
        if not parent_id:
            return ""
        parent = self.get_memory_node(parent_id)
        return str((parent or {}).get("path") or "")

    def _decode_memory_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["metadata"] = self._loads(data.get("metadata"), {})
        data["embedding"] = self._loads(data.get("embedding"), None)
        return data

    def _loads(self, value: Any, default: Any) -> Any:
        if value in (None, ""):
            return default
        try:
            return json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return default
