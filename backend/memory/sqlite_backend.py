"""Persistent memory backend using SQLite.

Stores conversation nodes, facts, goals, and skill metadata.
Used by Commander and API routes for long-term recall.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

from backend.storage.failure_pattern_store import SQLiteFailurePatternStore
from backend.storage.business_store import SQLiteBusinessStore
from backend.storage.memory_node_store import SQLiteMemoryNodeStore
from backend.storage.profile_store import SQLiteProfileStore
from backend.storage.session_store import SQLiteSessionStore
from backend.storage.trace_store import SQLiteTraceStore


logger = logging.getLogger(__name__)


class SQLiteBackend:
    """Compatibility backend for the main LengXiaobei runtime tables."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            from backend.config import PROJECT_ROOT

            db_path = Path(PROJECT_ROOT) / "data" / "sqlite" / "agent.db"
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = path
        self._business_store = SQLiteBusinessStore(self.connect)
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
            SQLiteBusinessStore.ensure_schema(conn)
            SQLiteFailurePatternStore.ensure_schema(conn)
            SQLiteProfileStore.ensure_schema(conn)
            SQLiteSessionStore.ensure_schema(conn)
            SQLiteTraceStore.ensure_schema(conn)

    @property
    def business(self) -> SQLiteBusinessStore:
        """Commercial-task ledger sharing the canonical runtime database."""

        return self._business_store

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
