from __future__ import annotations

import sqlite3
from pathlib import Path

from backend.memory.sqlite_backend import SQLiteBackend
from backend.storage.session_store import SQLiteSessionStore


def _connect_factory(db_path: Path):
    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    return connect


def _store(tmp_path: Path) -> SQLiteSessionStore:
    connect = _connect_factory(tmp_path / "sessions.db")
    with connect() as conn:
        SQLiteSessionStore.ensure_schema(conn)
    return SQLiteSessionStore(connect)


def test_session_store_records_searchable_conversation_turns(tmp_path: Path) -> None:
    store = _store(tmp_path)

    first = store.record_conversation_turn(
        channel="web",
        user_message="帮我看权限边界怎么设计",
        assistant_message="从最小权限和审计证据开始",
        session_id="sess-alpha",
    )
    second = store.record_conversation_turn(
        channel="web",
        user_message="权限边界还要考虑工具白名单",
        assistant_message="对，工具调用要能回放",
        session_id="sess-alpha",
    )

    assert first != second
    hits = store.search_sessions("权限边界", limit=10)

    assert len(hits) >= 2
    assert {hit["session_id"] for hit in hits} == {"sess-alpha"}
    assert all(hit["messages"][0]["role"] == "user" for hit in hits)
    assert all(hit.get("snippet") for hit in hits)


def test_session_store_short_cjk_query_uses_like_fallback(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_conversation_turn(
        channel="web",
        user_message="今晚吃什么",
        assistant_message="可以吃清淡一点",
        session_id="sess-food",
    )

    hits = store.search_sessions("吃", limit=5)

    assert len(hits) == 1
    assert hits[0]["session_id"] == "sess-food"
    assert hits[0]["rank"] is None
    assert "吃" in hits[0]["snippet"]


def test_session_store_chat_session_crud_and_active_flag(tmp_path: Path) -> None:
    store = _store(tmp_path)

    store.upsert_chat_session(
        "sess-a",
        name="A",
        metadata={"topic": "first"},
        is_active=True,
    )
    store.upsert_chat_session("sess-b", name="B", is_active=False)
    store.append_chat_message(
        "sess-a",
        role="user",
        content="第一句",
        token_count=3,
        metadata={"client_id": "c1"},
        timestamp=10.0,
    )
    store.append_chat_message(
        "sess-a",
        role="assistant",
        content="收到",
        token_count=2,
        timestamp=11.0,
    )
    store.set_chat_session_active("sess-b")
    assert store.archive_chat_session("sess-a") is True

    sessions = store.list_chat_sessions(limit=10)
    archived = store.list_chat_sessions(limit=10, include_archived=True)
    by_id = {row["id"]: row for row in sessions}
    archived_by_id = {row["id"]: row for row in archived}
    messages = store.get_chat_messages("sess-a")

    assert "sess-a" not in by_id
    assert archived_by_id["sess-a"]["archived"] == 1
    assert by_id["sess-b"]["is_active"] == 1
    assert archived_by_id["sess-a"]["metadata"] == '{"topic": "first"}'
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[0]["metadata"] == '{"client_id": "c1"}'
    assert store.get_chat_session("sess-a")["name"] == "A"

    assert store.archive_chat_session("sess-a", archived=False) is True
    assert "sess-a" in {row["id"] for row in store.list_chat_sessions(limit=10)}

    assert store.delete_chat_session("sess-a") is True
    assert store.get_chat_session("sess-a") is None
    assert store.get_chat_messages("sess-a") == []


def test_sqlite_backend_session_methods_delegate_to_session_store(tmp_path: Path) -> None:
    backend = SQLiteBackend(tmp_path / "agent.db")

    backend.upsert_chat_session("sess-main", name="Main", is_active=True)
    backend.append_chat_message("sess-main", role="user", content="hello")
    row_id = backend.record_conversation_turn(
        channel="web",
        user_message="hello",
        assistant_message="world",
        session_id="sess-main",
    )

    assert backend.get_chat_session("sess-main")["name"] == "Main"
    assert backend.get_chat_messages("sess-main")[0]["content"] == "hello"
    assert backend.search_sessions("hello")[0]["id"] == row_id
