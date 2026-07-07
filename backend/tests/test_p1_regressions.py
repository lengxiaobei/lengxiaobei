"""Regression tests for P1 fixes flagged in the 2026-06 review:

1. record_conversation_turn must allow many turns per session_id without
   colliding on the PK.  (Bug: original implementation used session.id
   as the row id; second turn raised UNIQUE constraint failed and the
   exception was swallowed.)
"""

from __future__ import annotations

from pathlib import Path

from backend.memory.sqlite_backend import SQLiteBackend


def test_record_conversation_turn_accumulates_under_same_session(tmp_path: Path) -> None:
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    session = "sess-aaaa"
    a = sqlite.record_conversation_turn(channel="web", user_message="ping", assistant_message="pong", session_id=session)
    b = sqlite.record_conversation_turn(channel="web", user_message="ping 2", assistant_message="pong 2", session_id=session)
    c = sqlite.record_conversation_turn(channel="web", user_message="ping 3", assistant_message="pong 3", session_id=session)
    # Three distinct row ids, all under the same session_id.
    assert len({a, b, c}) == 3

    # search_sessions returns all three rows when the session-shared
    # content matches.
    hits = sqlite.search_sessions("ping", limit=10)
    assert len(hits) == 3
    assert all(h.get("session_id") == session for h in hits)
