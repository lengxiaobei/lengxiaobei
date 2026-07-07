"""User profile persistence."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable


class SQLiteProfileStore:
    """Storage boundary for durable user/profile text snippets."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        self._connect = connect

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_profile (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )

    def get_user_profile(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM user_profile WHERE key=?",
                (key,),
            ).fetchone()
        return str(row["value"]) if row else None

    def set_user_profile(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_profile (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE
                SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, time.time()),
            )
