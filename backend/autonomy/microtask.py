"""Microtask: the unit of work the new autonomy engine acts on.

A MicroTask is **concrete, falsifiable, single-shot**.  It encodes:

  - where the work lives (``target_file``),
  - how to verify completion (``verifiable_by``, ``acceptance``),
  - what the original signal was (``source_type``, ``error_hash``).

The dedup id is deterministic in those four fields so the same lint /
test failure never re-enters the queue twice in a row (see ``compute_id``).

This module is intentionally narrow — it is a data layer.  Generation
lives in ``task_source.py`` and execution in ``task_runner.py``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, asdict, field
from typing import Any, Iterable, Literal


SourceType = Literal[
    "failing_test", "manual", "failure_event", "typecheck", "build", "lint", "todo", "reflection"
]

TaskStatus = Literal[
    "pending",          # discovered, waiting to run
    "running",          # currently being attempted
    "pending_review",   # patch passed verification, awaits human merge
    "passed",           # merged into main
    "reverted",         # last attempt failed, may retry until quarantined
    "quarantined",      # hit max_attempts, parked
    "dismissed",        # reviewer closed the task without merging
]

TestStatus = Literal[
    "passed",
    "failed",
    "syntax_error",
    "timeout",
    "missing_dependency",
    "flaky",
    "no_test_collected",
]

# Conservative priority map: failing tests beat type errors beat lint, etc.
# Reflection is intentionally lowest so it can't crowd out real signals.
PRIORITY_BY_SOURCE: dict[str, int] = {
    "failing_test": 10,
    "failure_event": 12,
    "manual": 15,
    "typecheck": 20,
    "build": 20,
    "lint": 30,
    "todo": 40,
    "reflection": 50,
}


@dataclass
class MicroTask:
    """A concrete, verifiable unit of work."""

    id: str
    source_type: str
    priority: int
    target_file: str
    verifiable_by: str
    acceptance: str
    error_hash: str
    error_message: str = ""
    status: str = "pending"
    attempts: int = 0
    max_attempts: int = 3
    last_run_id: str | None = None
    last_test_status: str | None = None
    last_test_output: str | None = None
    branch_name: str | None = None
    worktree_path: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row | dict[str, Any]) -> "MicroTask":
        d = dict(row)
        return cls(**{k: d[k] for k in d if k in cls.__dataclass_fields__})


# ── Deterministic id ─────────────────────────────────────────────


def compute_id(
    source_type: str,
    target_file: str,
    verifiable_by: str,
    error_message: str,
) -> tuple[str, str]:
    """Return ``(task_id, error_hash)`` for dedup.

    The id is stable across runs for the same underlying failure, so a
    re-discovery cycle finds the existing row instead of creating a
    duplicate.  We collapse whitespace on the error so cosmetic noise
    (timestamps, full paths) doesn't break dedup.
    """
    normalised = _normalise_error_for_hash(source_type, error_message)
    error_hash = hashlib.sha1(normalised.encode("utf-8")).hexdigest()[:12]
    parts = "|".join((source_type, target_file or "-", verifiable_by or "-", error_hash))
    task_id = hashlib.sha1(parts.encode("utf-8")).hexdigest()[:16]
    return task_id, error_hash


def _normalise_error_for_hash(source_type: str, error_message: str) -> str:
    """Collapse volatile evidence lines before computing the dedup id."""
    lines = (error_message or "").splitlines()
    if source_type == "failure_event":
        stable = [
            line for line in lines
            if not line.startswith(("failure_ids=", "linked_failure_count=", "sources="))
        ]
        return " ".join((line for line in stable if line.strip()))
    return " ".join((error_message or "").split())


def make_microtask(
    *,
    source_type: str,
    target_file: str,
    verifiable_by: str,
    acceptance: str,
    error_message: str = "",
    max_attempts: int = 3,
) -> MicroTask:
    """Factory that fills id, error_hash, and priority from the source."""
    task_id, error_hash = compute_id(source_type, target_file, verifiable_by, error_message)
    priority = PRIORITY_BY_SOURCE.get(source_type, 99)
    now = time.time()
    return MicroTask(
        id=task_id,
        source_type=source_type,
        priority=priority,
        target_file=target_file,
        verifiable_by=verifiable_by,
        acceptance=acceptance,
        error_hash=error_hash,
        error_message=error_message,
        max_attempts=max_attempts,
        created_at=now,
        updated_at=now,
    )


# ── Data layer ───────────────────────────────────────────────────


class MicroTaskStore:
    """Thin DAO over the ``microtasks`` table.

    Keeps the persistence concerns out of the discovery and runner code
    so they can be unit-tested with a stub list backend.
    """

    def __init__(self, sqlite_backend: Any):
        self.backend = sqlite_backend

    # Reads ------------------------------------------------------------

    def get(self, task_id: str) -> MicroTask | None:
        with self.backend.connect() as conn:
            row = conn.execute(
                "SELECT * FROM microtasks WHERE id = ?", (task_id,)
            ).fetchone()
        return MicroTask.from_row(row) if row else None

    def list_by_status(
        self, statuses: Iterable[str], limit: int = 100
    ) -> list[MicroTask]:
        statuses = tuple(statuses)
        if not statuses:
            return []
        placeholders = ",".join("?" * len(statuses))
        with self.backend.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM microtasks WHERE status IN ({placeholders}) "
                f"ORDER BY priority ASC, updated_at DESC LIMIT ?",
                (*statuses, limit),
            ).fetchall()
        return [MicroTask.from_row(r) for r in rows]

    def next_pending(self) -> MicroTask | None:
        """Highest priority pending task, oldest first within tier."""
        with self.backend.connect() as conn:
            row = conn.execute(
                "SELECT * FROM microtasks WHERE status = 'pending' "
                "ORDER BY priority ASC, created_at ASC LIMIT 1"
            ).fetchone()
        return MicroTask.from_row(row) if row else None

    # Writes -----------------------------------------------------------

    def upsert_pending(self, task: MicroTask) -> tuple[MicroTask, bool]:
        """Insert task if new; on conflict, keep the existing row.

        Returns ``(row, created)``.  We never overwrite an in-flight
        task with a fresh "pending" copy — that would erase progress.
        """
        existing = self.get(task.id)
        if existing:
            return existing, False
        with self.backend.connect() as conn:
            conn.execute(
                """INSERT INTO microtasks
                   (id, source_type, priority, target_file, verifiable_by,
                    acceptance, error_hash, error_message, status, attempts,
                    max_attempts, last_run_id, last_test_status,
                    last_test_output, branch_name, worktree_path,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task.id, task.source_type, task.priority, task.target_file,
                    task.verifiable_by, task.acceptance, task.error_hash,
                    task.error_message, task.status, task.attempts,
                    task.max_attempts, task.last_run_id, task.last_test_status,
                    task.last_test_output, task.branch_name, task.worktree_path,
                    task.created_at, task.updated_at,
                ),
            )
        return task, True

    def update(self, task_id: str, **fields: Any) -> MicroTask | None:
        if not fields:
            return self.get(task_id)
        fields = {k: v for k, v in fields.items() if k in MicroTask.__dataclass_fields__}
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [task_id]
        with self.backend.connect() as conn:
            conn.execute(f"UPDATE microtasks SET {cols} WHERE id = ?", values)
        return self.get(task_id)

    def bump_attempts(self, task_id: str) -> MicroTask | None:
        current = self.get(task_id)
        if not current:
            return None
        attempts = current.attempts + 1
        status = current.status
        if attempts >= current.max_attempts and status not in ("passed", "pending_review"):
            status = "quarantined"
        return self.update(task_id, attempts=attempts, status=status)

    def counts(self) -> dict[str, int]:
        with self.backend.connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM microtasks GROUP BY status"
            ).fetchall()
        return {row["status"]: row["c"] for row in rows}

    def record_tick(
        self,
        *,
        task_id: str | None,
        action: str,
        detail: str = "",
        test_status: str | None = None,
        branch: str | None = None,
        sha: str | None = None,
        elapsed_ms: float = 0.0,
    ) -> str:
        """Persist one runner tick outcome for durable impact metrics."""
        tick_id = str(uuid.uuid4())
        with self.backend.connect() as conn:
            conn.execute(
                """INSERT INTO microtask_ticks
                   (id, task_id, action, detail, test_status, branch, sha, elapsed_ms, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    tick_id,
                    task_id,
                    action,
                    detail[-4000:] if detail else "",
                    test_status,
                    branch,
                    sha,
                    float(elapsed_ms or 0.0),
                    time.time(),
                ),
            )
        return tick_id

    def tick_stats(self) -> dict[str, Any]:
        """Return durable aggregate stats for all recorded ticks."""
        with self.backend.connect() as conn:
            total = conn.execute("SELECT COUNT(*) AS c FROM microtask_ticks").fetchone()["c"]
            by_action_rows = conn.execute(
                "SELECT action, COUNT(*) AS c FROM microtask_ticks GROUP BY action"
            ).fetchall()
            by_test_rows = conn.execute(
                "SELECT test_status, COUNT(*) AS c FROM microtask_ticks "
                "WHERE test_status IS NOT NULL GROUP BY test_status"
            ).fetchall()
        by_action = {row["action"]: row["c"] for row in by_action_rows}
        by_test_status = {row["test_status"]: row["c"] for row in by_test_rows}
        productive = by_action.get("passed", 0)
        reverted = by_action.get("reverted", 0)
        return {
            "total_ticks": total,
            "productive_ticks": productive,
            "reverted_ticks": reverted,
            "quarantined_ticks": by_action.get("quarantined", 0),
            "no_task_ticks": by_action.get("no_task", 0),
            "error_ticks": by_action.get("error", 0),
            "productive_ratio": productive / total if total else 0.0,
            "reverted_ratio": reverted / total if total else 0.0,
            "by_test_status": by_test_status,
        }

    def recent_ticks(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent persisted tick outcomes for audit/debug UI."""
        limit = min(max(int(limit or 1), 1), 100)
        with self.backend.connect() as conn:
            rows = conn.execute(
                "SELECT id, task_id, action, detail, test_status, branch, sha, elapsed_ms, created_at "
                "FROM microtask_ticks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]


# ── Convenience: serialise a snapshot for the audit log ─────────


def task_snapshot_json(task: MicroTask) -> str:
    return json.dumps(task.to_dict(), ensure_ascii=False)
