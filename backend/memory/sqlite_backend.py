"""Persistent memory backend using SQLite.

Stores conversation nodes, facts, goals, and skill metadata.
Used by Commander and API routes for long-term recall.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Iterator

from backend.storage.failure_pattern_store import SQLiteFailurePatternStore
from backend.storage.memory_node_store import SQLiteMemoryNodeStore
from backend.storage.microtask_store import SQLiteMicroTaskStore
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
        results = self._backend.search_memory_nodes(
            query,
            limit=limit,
            node_types=node_types,
        )
        return [self._to_flat_format(r) for r in results]

    def list_recent(
        self, limit: int = 20, node_types: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Return the most recent memory nodes."""
        results = self._backend.list_recent_memory_nodes(
            limit=limit,
            node_types=node_types,
        )
        return [self._to_flat_format(r) for r in results]

    def get_context_window(self, before_ts: float, limit: int = 30) -> list[dict[str, Any]]:
        """Get recent nodes before a given timestamp for context building."""
        results = self._backend.memory_context_window(before_ts, limit=limit)
        return [self._to_flat_format(r) for r in results]

    def count(self, node_type: str | None = None) -> int:
        return self._backend.count(node_type=node_type)

    def iter_nodes(
        self, node_type: str | None = None, batch_size: int = 100
    ) -> Iterator[dict[str, Any]]:
        """Yield all nodes, optionally filtered by type.  For batch processing."""
        for row in self._backend.iter_memory_nodes(
            node_type=node_type,
            batch_size=batch_size,
        ):
            yield self._to_flat_format(row)

    # -- Maintenance ------------------------------------------------------

    def prune(self, keep_count: int = 5000) -> int:
        """Remove oldest nodes beyond *keep_count*.  Returns count removed."""
        total = self.count()
        if total <= keep_count:
            return 0
        return self._backend.prune_memory_nodes(keep_count=keep_count)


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
        self._memory_node_store = SQLiteMemoryNodeStore(self.connect)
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
            SQLiteMemoryNodeStore.ensure_schema(conn)
            SQLiteFailurePatternStore.ensure_schema(conn)
            SQLiteMicroTaskStore.ensure_schema(conn)
            SQLiteProfileStore.ensure_schema(conn)
            SQLiteSessionStore.ensure_schema(conn)
            SQLiteTraceStore.ensure_schema(conn)

    def bump_recall(self, node_ids: list[str]) -> None:
        self._memory_node_store.bump_recall(node_ids)

    def mark_archived(self, node_ids: list[str], archived: bool = True) -> int:
        return self._memory_node_store.mark_archived(node_ids, archived=archived)

    def delete_archived_older_than(self, cutoff_ts: float) -> int:
        return self._memory_node_store.delete_archived_older_than(cutoff_ts)

    def find_decayed(
        self,
        older_than_seconds: float,
        keep_types: tuple[str, ...] = (),
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        return self._memory_node_store.find_decayed(
            older_than_seconds,
            keep_types=keep_types,
            limit=limit,
        )

    def list_archived(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._memory_node_store.list_archived(limit=limit)

    def find_similar_pairs(
        self,
        similarity_threshold: float = 0.85,
        max_nodes: int = 500,
    ) -> list[tuple[dict[str, Any], dict[str, Any], float]]:
        return self._memory_node_store.find_similar_pairs(
            similarity_threshold=similarity_threshold,
            max_nodes=max_nodes,
        )

    def insert_memory_node(
        self,
        content: str,
        node_type: str = "knowledge",
        parent_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        summary: str | None = None,
        embedding: list[float] | None = None,
    ) -> dict[str, Any]:
        return self._memory_node_store.insert_memory_node(
            content=content,
            node_type=node_type,
            parent_id=parent_id,
            metadata=metadata,
            summary=summary,
            embedding=embedding,
        )

    def update_memory_node(self, node_id: str | int, **changes: Any) -> dict[str, Any] | None:
        return self._memory_node_store.update_memory_node(node_id, **changes)

    def delete_memory_node(self, node_id: str | int) -> bool:
        return self._memory_node_store.delete_memory_node(node_id)

    def get_memory_node(self, node_id: str | int) -> dict[str, Any] | None:
        return self._memory_node_store.get_memory_node(node_id)

    def list_memory_nodes(
        self,
        limit: int = 100,
        offset: int = 0,
        node_type: str | None = None,
        parent_id: str | None = None,
        include_embedding: bool = False,
    ) -> list[dict[str, Any]]:
        return self._memory_node_store.list_memory_nodes(
            limit=limit,
            offset=offset,
            node_type=node_type,
            parent_id=parent_id,
            include_embedding=include_embedding,
        )

    def count(self, node_type: str | None = None) -> int:
        return self._memory_node_store.count(node_type=node_type)

    def search_memory_nodes(
        self,
        query: str,
        limit: int = 10,
        node_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self._memory_node_store.search_memory_nodes(
            query,
            limit=limit,
            node_types=node_types,
        )

    def list_recent_memory_nodes(
        self,
        limit: int = 20,
        node_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self._memory_node_store.list_recent(
            limit=limit,
            node_types=node_types,
        )

    def memory_context_window(self, before_ts: float, limit: int = 30) -> list[dict[str, Any]]:
        return self._memory_node_store.context_window(before_ts, limit=limit)

    def iter_memory_nodes(
        self,
        node_type: str | None = None,
        batch_size: int = 100,
    ) -> Iterator[dict[str, Any]]:
        yield from self._memory_node_store.iter_nodes(
            node_type=node_type,
            batch_size=batch_size,
        )

    def prune_memory_nodes(self, keep_count: int = 5000) -> int:
        return self._memory_node_store.prune(keep_count=keep_count)

    def search_memory_nodes_by_keywords(
        self, keywords: list[str], limit: int = 50
    ) -> list[dict[str, Any]]:
        return self._memory_node_store.search_memory_nodes_by_keywords(
            keywords,
            limit=limit,
        )

    def memory_tree(self, root_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        return self._memory_node_store.memory_tree(root_id=root_id, limit=limit)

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
        archived: bool = False,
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
            archived=archived,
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

    def list_chat_sessions(
        self,
        limit: int = 100,
        *,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        return self._session_store.list_chat_sessions(
            limit=limit,
            include_archived=include_archived,
        )

    def get_chat_session(self, session_id: str) -> dict[str, Any] | None:
        return self._session_store.get_chat_session(session_id)

    def get_chat_messages(
        self, session_id: str, limit: int | None = None
    ) -> list[dict[str, Any]]:
        return self._session_store.get_chat_messages(session_id, limit=limit)

    def delete_chat_session(self, session_id: str) -> bool:
        return self._session_store.delete_chat_session(session_id)

    def archive_chat_session(self, session_id: str, archived: bool = True) -> bool:
        return self._session_store.archive_chat_session(
            session_id,
            archived=archived,
        )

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
