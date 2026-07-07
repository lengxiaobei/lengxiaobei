"""Memory node storage boundary.

Owns the ``memory_nodes`` schema, CRUD, archive metadata, and keyword search.
``SQLiteBackend`` keeps compatibility wrappers for existing callers.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any, Iterator


class SQLiteMemoryNodeStore:
    """Storage boundary for long-term memory nodes."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        self._connect = connect

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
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
            """
        )
        SQLiteMemoryNodeStore.migrate(conn)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_memory_archived ON memory_nodes(archived)")

    @staticmethod
    def migrate(conn: sqlite3.Connection) -> None:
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
                    pass

    def bump_recall(self, node_ids: list[str]) -> None:
        if not node_ids:
            return
        now = time.time()
        with self._connect() as conn:
            conn.executemany(
                "UPDATE memory_nodes SET last_recalled_at=?, recall_count=recall_count+1 WHERE id=?",
                [(now, str(nid)) for nid in node_ids],
            )

    def mark_archived(self, node_ids: list[str], archived: bool = True) -> int:
        if not node_ids:
            return 0
        flag = 1 if archived else 0
        with self._connect() as conn:
            conn.executemany(
                "UPDATE memory_nodes SET archived=? WHERE id=?",
                [(flag, str(nid)) for nid in node_ids],
            )
        return len(node_ids)

    def delete_archived_older_than(self, cutoff_ts: float) -> int:
        with self._connect() as conn:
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
        cutoff = time.time() - older_than_seconds
        placeholders = ""
        params: list[Any] = [cutoff, cutoff]
        if keep_types:
            placeholders = f" AND type NOT IN ({', '.join('?' * len(keep_types))})"
            params.extend(keep_types)
        params.append(limit)
        with self._connect() as conn:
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
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_nodes WHERE archived=1 ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_normalize_memory_record(dict(r)) for r in rows]

    def find_similar_pairs(
        self,
        similarity_threshold: float = 0.85,
        max_nodes: int = 500,
    ) -> list[tuple[dict[str, Any], dict[str, Any], float]]:
        with self._connect() as conn:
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
            cjk = re.findall(r"[\u4e00-\u9fff]", text or "")
            latin = re.findall(r"[a-zA-Z0-9]+", (text or "").lower())
            return set(cjk) | set(latin)

        tokenized = [
            (r, tokens((r["content"] or "") + " " + (r["summary"] or "")))
            for r in rows
        ]
        tokenized = [(r, t) for r, t in tokenized if len(t) >= 3]
        pairs: list[tuple[dict[str, Any], dict[str, Any], float]] = []
        for i in range(len(tokenized)):
            ri, ti = tokenized[i]
            for j in range(i + 1, len(tokenized)):
                rj, tj = tokenized[j]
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
        path = (
            f"{parent_path.rstrip('/')}/{node_type}/{node_id}"
            if parent_path else f"/{node_type}/{node_id}"
        )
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
        with self._connect() as conn:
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
            json.dumps(value, ensure_ascii=False)
            if key in {"metadata", "embedding"} and value is not None else value
            for key, value in updates.items()
        ]
        with self._connect() as conn:
            conn.execute(f"UPDATE memory_nodes SET {assignments} WHERE id=?", [*values, str(node_id)])
        return self.get_memory_node(node_id)

    def delete_memory_node(self, node_id: str | int) -> bool:
        with self._connect() as conn:
            conn.execute(
                "UPDATE memory_nodes SET parent_id=NULL, updated_at=? WHERE parent_id=?",
                (time.time(), str(node_id)),
            )
            cur = conn.execute("DELETE FROM memory_nodes WHERE id=?", (str(node_id),))
        return cur.rowcount > 0

    def get_memory_node(self, node_id: str | int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM memory_nodes WHERE id=?", (str(node_id),)).fetchone()
        return _decode_memory_row(row) if row else None

    def list_memory_nodes(
        self,
        limit: int = 100,
        offset: int = 0,
        node_type: str | None = None,
        parent_id: str | None = None,
        include_embedding: bool = False,
    ) -> list[dict[str, Any]]:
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
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM memory_nodes {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = _decode_memory_row(row)
            if "type" in item and "node_type" not in item:
                item["node_type"] = item.pop("type")
            if not include_embedding:
                item.pop("embedding", None)
            out.append(item)
        return out

    def count(self, node_type: str | None = None) -> int:
        with self._connect() as conn:
            if node_type:
                row = conn.execute(
                    "SELECT COUNT(*) as c FROM memory_nodes WHERE type=?",
                    (node_type,),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) as c FROM memory_nodes").fetchone()
        return row["c"] if row else 0

    def search_memory_nodes(
        self,
        query: str,
        limit: int = 10,
        node_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        query = (query or "").strip().lower()
        type_clause = ""
        type_params: list[Any] = []
        if node_types:
            type_clause = f" AND type IN ({', '.join('?' * len(node_types))})"
            type_params.extend(node_types)
        with self._connect() as conn:
            if not query:
                rows = conn.execute(
                    (
                        "SELECT * FROM memory_nodes WHERE 1=1"
                        f"{type_clause} ORDER BY updated_at DESC LIMIT ?"
                    ),
                    (*type_params, limit),
                ).fetchall()
            else:
                like = f"%{query}%"
                rows = conn.execute(
                    f"""
                    SELECT * FROM memory_nodes
                    WHERE (LOWER(content) LIKE ? OR LOWER(summary) LIKE ?
                       OR LOWER(path) LIKE ? OR LOWER(metadata) LIKE ?)
                       {type_clause}
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (like, like, like, like, *type_params, limit),
                ).fetchall()
        return [_decode_memory_row(row) for row in rows]

    def list_recent(
        self,
        limit: int = 20,
        node_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if node_types:
            placeholders = ", ".join("?" * len(node_types))
            with self._connect() as conn:
                rows = conn.execute(
                    f"SELECT * FROM memory_nodes WHERE type IN ({placeholders})"
                    " ORDER BY updated_at DESC LIMIT ?",
                    (*node_types, limit),
                ).fetchall()
            return [_decode_memory_row(row) for row in rows]
        return self.list_memory_nodes(limit=limit, include_embedding=True)

    def context_window(self, before_ts: float, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_nodes WHERE created_at < ? ORDER BY created_at DESC LIMIT ?",
                (before_ts, limit),
            ).fetchall()
        return [_decode_memory_row(row) for row in rows]

    def iter_nodes(
        self,
        node_type: str | None = None,
        batch_size: int = 100,
    ) -> Iterator[dict[str, Any]]:
        offset = 0
        while True:
            with self._connect() as conn:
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
                yield _decode_memory_row(row)
            if len(rows) < batch_size:
                break
            offset += batch_size

    def prune(self, keep_count: int = 5000) -> int:
        total = self.count()
        if total <= keep_count:
            return 0
        to_remove = total - keep_count
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM memory_nodes ORDER BY created_at ASC LIMIT ?",
                (to_remove,),
            ).fetchall()
            for row in rows:
                conn.execute("DELETE FROM memory_nodes WHERE id = ?", (row["id"],))
        return len(rows)

    def search_memory_nodes_by_keywords(
        self, keywords: list[str], limit: int = 50
    ) -> list[dict[str, Any]]:
        if not keywords:
            return []
        conditions: list[str] = []
        params: list[Any] = []
        for kw in keywords:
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
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_decode_memory_row(row) for row in rows]

    def memory_tree(self, root_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        with self._connect() as conn:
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
        return [_decode_memory_row(row) for row in rows]

    def _parent_path(self, parent_id: str | None) -> str:
        if not parent_id:
            return ""
        parent = self.get_memory_node(parent_id)
        return str((parent or {}).get("path") or "")


def _normalize_memory_record(rec: dict[str, Any]) -> dict[str, Any]:
    metadata = rec.get("metadata")
    if isinstance(metadata, str):
        metadata = _loads(metadata, {})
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


def _decode_memory_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["metadata"] = _loads(data.get("metadata"), {})
    data["embedding"] = _loads(data.get("embedding"), None)
    return data


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default
