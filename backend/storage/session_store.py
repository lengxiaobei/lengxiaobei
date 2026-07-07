"""Conversation and chat-session persistence.

This module owns durable chat sessions, per-turn conversation history, and the
FTS search index used by ``/api/conversations/search``. ``SQLiteBackend`` keeps
compatibility wrappers so callers can migrate gradually.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any


logger = logging.getLogger(__name__)


class SQLiteSessionStore:
    """Storage boundary for conversations, sessions, and message search."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        self._connect = connect

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                channel TEXT NOT NULL,
                messages TEXT NOT NULL,
                session_id TEXT,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_conversations_session ON conversations(session_id);
            CREATE INDEX IF NOT EXISTS idx_conversations_created ON conversations(created_at);

            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                max_context_tokens INTEGER NOT NULL,
                metadata TEXT DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                compaction_count INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 0,
                archived INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS chat_session_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata TEXT DEFAULT '{}',
                token_count INTEGER DEFAULT 0,
                timestamp REAL NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_chatmsg_session ON chat_session_messages(session_id);
            CREATE INDEX IF NOT EXISTS idx_chatmsg_timestamp ON chat_session_messages(timestamp);

            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                content,
                session_id UNINDEXED,
                content_id UNINDEXED,
                role UNINDEXED,
                channel UNINDEXED,
                tokenize='trigram'
            );
            """
        )
        SQLiteSessionStore.migrate_conversations(conn)
        SQLiteSessionStore.migrate_chat_sessions(conn)

    @staticmethod
    def migrate_conversations(conn: sqlite3.Connection) -> None:
        """Add session_id to legacy conversation rows when needed."""
        cursor = conn.execute("PRAGMA table_info(conversations)")
        existing = {row[1] for row in cursor.fetchall()}
        if "session_id" not in existing:
            try:
                conn.execute("ALTER TABLE conversations ADD COLUMN session_id TEXT")
            except Exception:
                pass
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_session ON conversations(session_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_created ON conversations(created_at)"
        )

    @staticmethod
    def migrate_chat_sessions(conn: sqlite3.Connection) -> None:
        """Add archive support to legacy chat session tables."""
        cursor = conn.execute("PRAGMA table_info(chat_sessions)")
        existing = {row[1] for row in cursor.fetchall()}
        if "archived" not in existing:
            try:
                conn.execute("ALTER TABLE chat_sessions ADD COLUMN archived INTEGER DEFAULT 0")
            except Exception:
                pass

    def search_sessions(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return []

        results: list[dict[str, Any]] = []
        with self._connect() as conn:
            fts_count = conn.execute("SELECT count(*) FROM messages_fts").fetchone()[0]
            tokens = [t for t in re.findall(r"[\w一-鿿]+", query, re.UNICODE) if t]
            tokens_long = [t for t in tokens if len(t) >= 3]
            if fts_count > 0 and tokens_long:
                match_expr = " OR ".join(f'"{t}"' for t in tokens_long)
                try:
                    rows = conn.execute(
                        """
                        SELECT fts.content_id, fts.session_id, fts.role, fts.channel,
                               snippet(messages_fts, 0, '<<', '>>', '…', 16) AS snippet,
                               bm25(messages_fts) AS rank,
                               c.created_at, c.messages
                        FROM messages_fts AS fts
                        JOIN conversations AS c ON c.id = fts.content_id
                        WHERE messages_fts MATCH ?
                        ORDER BY rank LIMIT ?
                        """,
                        (match_expr, limit),
                    ).fetchall()
                    for row in rows:
                        item = dict(row)
                        item["messages"] = _loads(item.get("messages"), [])
                        item["id"] = item.pop("content_id")
                        results.append(item)
                    if results:
                        return results
                except sqlite3.OperationalError as exc:
                    logger.debug("FTS MATCH failed (%s); falling back to LIKE", exc)

            like = f"%{query.lower()}%"
            rows = conn.execute(
                """
                SELECT * FROM conversations
                WHERE LOWER(messages) LIKE ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (like, limit),
            ).fetchall()
        for row in rows:
            item = dict(row)
            parsed = _loads(item.get("messages"), [])
            item["messages"] = parsed if isinstance(parsed, list) else []
            q = query.strip().lower()
            snippet = ""
            for message in item["messages"]:
                content = str(message.get("content") or "")
                if q and q in content.lower():
                    idx = content.lower().find(q)
                    start = max(0, idx - 40)
                    snippet = ("…" if start > 0 else "") + content[start:start + 200]
                    break
            item["snippet"] = snippet
            item.setdefault("rank", None)
            item.setdefault("role", None)
            results.append(item)
        return results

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
        row_id = uuid.uuid4().hex
        now = time.time()
        payload = json.dumps(
            [
                {"role": "user", "content": user_message, "ts": now},
                {"role": "assistant", "content": assistant_message, "ts": now},
            ],
            ensure_ascii=False,
        )
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO conversations (id, user_id, channel, messages, session_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (row_id, user_id, channel or "web", payload, session_id, now),
            )
            conn.executemany(
                """INSERT INTO messages_fts (content, session_id, content_id, role, channel)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    (user_message or "", session_id, row_id, "user", channel or "web"),
                    (assistant_message or "", session_id, row_id, "assistant", channel or "web"),
                ],
            )
        return row_id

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
        now = time.time()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT created_at FROM chat_sessions WHERE id=?", (session_id,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """INSERT INTO chat_sessions
                       (id, name, agent_id, max_context_tokens, metadata,
                        created_at, updated_at, is_active, archived)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        session_id,
                        name,
                        agent_id,
                        max_context_tokens,
                        meta_json,
                        now,
                        now,
                        1 if is_active else 0,
                        1 if archived else 0,
                    ),
                )
            else:
                conn.execute(
                    """UPDATE chat_sessions
                       SET name=?, agent_id=?, max_context_tokens=?, metadata=?,
                           updated_at=?, is_active=?, archived=?
                       WHERE id=?""",
                    (
                        name,
                        agent_id,
                        max_context_tokens,
                        meta_json,
                        now,
                        1 if is_active else 0,
                        1 if archived else 0,
                        session_id,
                    ),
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
        ts = timestamp if timestamp is not None else time.time()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO chat_session_messages
                   (session_id, role, content, metadata, token_count, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (session_id, role, content, meta_json, token_count, ts),
            )
            conn.execute(
                "UPDATE chat_sessions SET updated_at=? WHERE id=?",
                (ts, session_id),
            )

    def list_chat_sessions(
        self,
        limit: int = 100,
        *,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if include_archived:
                rows = conn.execute(
                    """SELECT * FROM chat_sessions
                       ORDER BY archived ASC, updated_at DESC LIMIT ?""",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM chat_sessions
                       WHERE COALESCE(archived, 0)=0
                       ORDER BY updated_at DESC LIMIT ?""",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def get_chat_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM chat_sessions WHERE id=?", (session_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_chat_messages(
        self,
        session_id: str,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if limit is not None:
                rows = conn.execute(
                    """SELECT * FROM chat_session_messages
                       WHERE session_id=? ORDER BY timestamp ASC, id ASC LIMIT ?""",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM chat_session_messages
                       WHERE session_id=? ORDER BY timestamp ASC, id ASC""",
                    (session_id,),
                ).fetchall()
        return [dict(row) for row in rows]

    def delete_chat_session(self, session_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))
        return cur.rowcount > 0

    def archive_chat_session(self, session_id: str, archived: bool = True) -> bool:
        now = time.time()
        with self._connect() as conn:
            cur = conn.execute(
                """UPDATE chat_sessions
                   SET archived=?, is_active=CASE WHEN ? THEN 0 ELSE is_active END,
                       updated_at=?
                   WHERE id=?""",
                (1 if archived else 0, 1 if archived else 0, now, session_id),
            )
        return cur.rowcount > 0

    def set_chat_session_active(self, session_id: str | None) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE chat_sessions SET is_active=0")
            if session_id:
                conn.execute(
                    "UPDATE chat_sessions SET is_active=1, archived=0 WHERE id=?",
                    (session_id,),
                )


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default
