"""MicroTask table schema.

The MicroTask DAO still lives in ``backend.autonomy.microtask`` while that
internal runner remains isolated from the product path. This module owns the
SQLite schema so ``SQLiteBackend`` no longer carries autonomy table DDL inline.
"""

from __future__ import annotations

import sqlite3


class SQLiteMicroTaskStore:
    """Storage boundary for MicroTask queue and tick-history tables."""

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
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
