"""Failure-pattern persistence for repair feedback."""

from __future__ import annotations

import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any


class SQLiteFailurePatternStore:
    """Storage boundary for recurring tool/runtime failure signatures."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        self._connect = connect

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS failure_patterns (
                id TEXT PRIMARY KEY,
                pattern TEXT NOT NULL,
                tool TEXT,
                error_signature TEXT NOT NULL,
                occurrence_count INTEGER DEFAULT 1,
                first_seen_at REAL NOT NULL,
                last_seen_at REAL NOT NULL,
                resolution TEXT,
                resolved INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_failure_patterns_tool ON failure_patterns(tool);
            CREATE INDEX IF NOT EXISTS idx_failure_patterns_resolved ON failure_patterns(resolved);
            """
        )

    def record_failure_pattern(
        self,
        pattern: str,
        tool: str,
        error_signature: str,
        resolution: str = "",
    ) -> str:
        """Record or increment a failure pattern. Returns pattern id."""
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, occurrence_count FROM failure_patterns WHERE error_signature=? AND tool=? AND resolved=0",
                (error_signature, tool),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE failure_patterns SET occurrence_count=occurrence_count+1, last_seen_at=? WHERE id=?",
                    (time.time(), existing["id"]),
                )
                return existing["id"]
            pattern_id = uuid.uuid4().hex
            now = time.time()
            conn.execute(
                """INSERT INTO failure_patterns
                   (id, pattern, tool, error_signature, occurrence_count,
                    first_seen_at, last_seen_at, resolution)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?)""",
                (pattern_id, pattern, tool, error_signature, now, now, resolution),
            )
        return pattern_id

    def get_failure_patterns(
        self,
        tool: str | None = None,
        unresolved_only: bool = True,
        min_occurrences: int = 2,
    ) -> list[dict[str, Any]]:
        """Get failure patterns, optionally filtered by tool."""
        clauses = []
        params: list[Any] = []
        if unresolved_only:
            clauses.append("resolved=0")
        if tool:
            clauses.append("tool=?")
            params.append(tool)
        clauses.append("occurrence_count>=?")
        params.append(min_occurrences)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM failure_patterns {where} ORDER BY occurrence_count DESC, last_seen_at DESC",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def resolve_failure_pattern(self, pattern_id: str, resolution: str = "") -> None:
        """Mark a failure pattern as resolved."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE failure_patterns SET resolved=1, resolution=?, last_seen_at=? WHERE id=?",
                (resolution, time.time(), pattern_id),
            )
