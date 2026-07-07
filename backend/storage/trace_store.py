"""Run-scoped execution trace storage.

This module owns ``agent_runs``, ``agent_steps``, ``tool_calls``, and
``reflections``. ``SQLiteBackend`` keeps compatibility wrappers, but the trace
schema and query behavior live here.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any


class SQLiteTraceStore:
    """Storage boundary for run-scoped trace/evidence tables."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        self._connect = connect

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS agent_runs (
                id TEXT PRIMARY KEY,
                user_message TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'web',
                status TEXT NOT NULL DEFAULT 'running',
                final_reply TEXT,
                total_tool_calls INTEGER DEFAULT 0,
                total_steps INTEGER DEFAULT 0,
                elapsed_ms REAL DEFAULT 0,
                created_at REAL NOT NULL,
                finished_at REAL,
                session_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_agent_runs_created ON agent_runs(created_at);
            CREATE INDEX IF NOT EXISTS idx_agent_runs_status ON agent_runs(status);

            CREATE TABLE IF NOT EXISTS agent_steps (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                step_index INTEGER NOT NULL,
                phase TEXT NOT NULL,
                llm_input_tokens INTEGER DEFAULT 0,
                llm_output_tokens INTEGER DEFAULT 0,
                tool_calls_count INTEGER DEFAULT 0,
                summary TEXT,
                elapsed_ms REAL DEFAULT 0,
                created_at REAL NOT NULL,
                FOREIGN KEY (run_id) REFERENCES agent_runs(id)
            );
            CREATE INDEX IF NOT EXISTS idx_agent_steps_run ON agent_steps(run_id);

            CREATE TABLE IF NOT EXISTS tool_calls (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                step_id TEXT,
                tool TEXT NOT NULL,
                args TEXT NOT NULL,
                result TEXT,
                error TEXT,
                ok INTEGER NOT NULL DEFAULT 1,
                elapsed_ms REAL DEFAULT 0,
                created_at REAL NOT NULL,
                FOREIGN KEY (run_id) REFERENCES agent_runs(id)
            );
            CREATE INDEX IF NOT EXISTS idx_tool_calls_run ON tool_calls(run_id);

            CREATE TABLE IF NOT EXISTS reflections (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'auto',
                trigger TEXT,
                diagnosis TEXT NOT NULL,
                lesson TEXT,
                skill_generated TEXT,
                created_at REAL NOT NULL,
                FOREIGN KEY (run_id) REFERENCES agent_runs(id)
            );
            CREATE INDEX IF NOT EXISTS idx_reflections_run ON reflections(run_id);
            """
        )
        SQLiteTraceStore.migrate_agent_runs(conn)

    @staticmethod
    def migrate_agent_runs(conn: sqlite3.Connection) -> None:
        """Add session_id to legacy ``agent_runs`` rows when needed."""
        cursor = conn.execute("PRAGMA table_info(agent_runs)")
        existing = {row[1] for row in cursor.fetchall()}
        if "session_id" not in existing:
            try:
                conn.execute("ALTER TABLE agent_runs ADD COLUMN session_id TEXT")
            except Exception:
                pass
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_session ON agent_runs(session_id)"
        )

    def start_run(
        self,
        user_message: str,
        channel: str = "web",
        session_id: str | None = None,
    ) -> str:
        run_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO agent_runs (id, user_message, channel, status, created_at, session_id)
                   VALUES (?, ?, ?, 'running', ?, ?)""",
                (run_id, user_message, channel, time.time(), session_id),
            )
        return run_id

    def finish_run(
        self,
        run_id: str,
        *,
        status: str = "completed",
        final_reply: str = "",
        total_tool_calls: int = 0,
        total_steps: int = 0,
        elapsed_ms: float = 0,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE agent_runs SET status=?, final_reply=?, total_tool_calls=?,
                   total_steps=?, elapsed_ms=?, finished_at=? WHERE id=?""",
                (
                    status,
                    final_reply,
                    total_tool_calls,
                    total_steps,
                    elapsed_ms,
                    time.time(),
                    run_id,
                ),
            )

    def reap_stale_runs(self, max_age_seconds: float = 600.0) -> int:
        cutoff = time.time() - max_age_seconds
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM agent_runs WHERE status='running' AND created_at < ?",
                (cutoff,),
            ).fetchall()
            if not rows:
                return 0
            ids = [row["id"] for row in rows]
            placeholders = ",".join("?" * len(ids))
            conn.execute(
                f"UPDATE agent_runs SET status='timeout', "
                f"final_reply='reaped by watchdog (no finish_run within window)', "
                f"finished_at=? WHERE id IN ({placeholders})",
                (time.time(), *ids),
            )
        return len(ids)

    def add_step(
        self,
        run_id: str,
        step_index: int,
        phase: str = "execute",
        summary: str = "",
        tool_calls_count: int = 0,
        elapsed_ms: float = 0,
    ) -> str:
        step_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO agent_steps (id, run_id, step_index, phase, tool_calls_count, summary, elapsed_ms, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    step_id,
                    run_id,
                    step_index,
                    phase,
                    tool_calls_count,
                    summary,
                    elapsed_ms,
                    time.time(),
                ),
            )
        return step_id

    def add_tool_call(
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
        call_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO tool_calls (id, run_id, step_id, tool, args, result, error, ok, elapsed_ms, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    call_id,
                    run_id,
                    step_id,
                    tool,
                    json.dumps(args, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False, default=str)
                    if result is not None
                    else None,
                    error,
                    1 if ok else 0,
                    elapsed_ms,
                    time.time(),
                ),
            )
        return call_id

    def add_reflection(
        self,
        run_id: str,
        diagnosis: str,
        *,
        kind: str = "auto",
        trigger: str = "",
        lesson: str = "",
        skill_generated: str = "",
    ) -> str:
        ref_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO reflections (id, run_id, kind, trigger, diagnosis, lesson, skill_generated, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    ref_id,
                    run_id,
                    kind,
                    trigger,
                    diagnosis,
                    lesson,
                    skill_generated,
                    time.time(),
                ),
            )
        return ref_id

    def list_runs(
        self,
        limit: int = 20,
        status: str | None = None,
        session_id: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if q:
            clauses.append("LOWER(user_message) LIKE ?")
            params.append(f"%{q.lower()}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        sql = f"SELECT * FROM agent_runs {where} ORDER BY created_at DESC LIMIT ?"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def get_steps(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_steps WHERE run_id=? ORDER BY step_index",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_tool_calls(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tool_calls WHERE run_id=? ORDER BY created_at",
                (run_id,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["args"] = _loads(item.get("args"), {})
            item["result"] = _loads(item.get("result"), item.get("result"))
            item["ok"] = bool(item.get("ok"))
            result.append(item)
        return result

    def get_reflections(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM reflections WHERE run_id=? ORDER BY created_at",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_full_run(self, run_id: str) -> dict[str, Any] | None:
        run = self.get_run(run_id)
        if not run:
            return None
        run["steps"] = self.get_steps(run_id)
        run["tool_calls"] = self.get_tool_calls(run_id)
        run["reflections"] = self.get_reflections(run_id)
        return run


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default

