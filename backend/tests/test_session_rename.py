"""Session rename — API + SessionManager + persistence.

The rename path is small but the persistence guarantee matters: a
renamed session must reload with the new name after a backend
restart (sessions hydrate from sqlite on boot).
"""

from __future__ import annotations

import asyncio
import tempfile
import os
from pathlib import Path

import pytest

from backend.api.routes.sessions import rename_session, RenameSessionRequest
from backend.core.session import SessionManager
from backend.memory.sqlite_backend import SQLiteBackend


class _Runtime:
    def __init__(self, sm: SessionManager) -> None:
        self.session_manager = sm


def test_session_manager_rename_updates_in_memory_and_persists(tmp_path):
    """Rename, then re-open a fresh SessionManager against the same
    sqlite file and confirm the new name comes back — this is the
    survival-across-restart guarantee."""
    db = SQLiteBackend(tmp_path / "agent.db")

    sm1 = SessionManager(sqlite=db)
    # Empty name → session_manager auto-generates a `session-<hex>` one
    s = sm1.create_session(name="")
    old_id = s.id
    assert s.name.startswith("session-"), f"expected auto-name, got {s.name!r}"

    assert sm1.rename_session(old_id, "调试天气功能") is True
    assert sm1.get_session(old_id).name == "调试天气功能"

    # A second SessionManager must hydrate the renamed value from sqlite.
    sm2 = SessionManager(sqlite=db)
    reloaded = sm2.get_session(old_id)
    assert reloaded is not None
    assert reloaded.name == "调试天气功能"
    # The old auto-name should not survive a restart.
    assert not reloaded.name.startswith("session-")


def test_session_manager_rename_unknown_id_returns_false(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    assert sm.rename_session("nonexistent-id", "anything") is False


def test_rename_session_route_rejects_empty_name(tmp_path):
    db = SQLiteBackend(tmp_path / "agent.db")
    sm = SessionManager(sqlite=db)
    s = sm.create_session()
    rt = _Runtime(sm)

    # Whitespace-only → 422
    with pytest.raises(Exception) as ei:
        asyncio.run(rename_session(s.id, RenameSessionRequest(name="   "), rt=rt))
    # HTTPException carries .detail; pydantic ValidationError doesn't.
    detail = getattr(ei.value, "detail", str(ei.value))
    assert "empty" in str(detail).lower() or "name" in str(detail).lower()

    # Empty string → 422
    with pytest.raises(Exception) as ei:
        asyncio.run(rename_session(s.id, RenameSessionRequest(name=""), rt=rt))


def test_rename_session_route_rejects_oversized_name(tmp_path):
    db = SQLiteBackend(tmp_path / "agent.db")
    sm = SessionManager(sqlite=db)
    s = sm.create_session()
    rt = _Runtime(sm)

    # Pydantic raises ValidationError before the route is even called;
    # what we care about is that an oversized name is rejected.
    with pytest.raises(Exception) as ei:
        asyncio.run(
            rename_session(s.id, RenameSessionRequest(name="x" * 200), rt=rt),
        )
    msg = str(ei.value).lower()
    assert "name" in msg or "max_length" in msg or "string_too_long" in msg or "too_long" in msg


def test_rename_session_route_404s_unknown_session(tmp_path):
    db = SQLiteBackend(tmp_path / "agent.db")
    sm = SessionManager(sqlite=db)
    rt = _Runtime(sm)

    with pytest.raises(Exception) as ei:
        asyncio.run(
            rename_session("does-not-exist", RenameSessionRequest(name="ok"), rt=rt),
        )
    assert "404" in str(ei.value) or "not found" in str(ei.value.detail).lower()


def test_rename_session_route_returns_new_name(tmp_path):
    db = SQLiteBackend(tmp_path / "agent.db")
    sm = SessionManager(sqlite=db)
    s = sm.create_session(name="auto")
    rt = _Runtime(sm)

    res = asyncio.run(
        rename_session(s.id, RenameSessionRequest(name="  调试 SSE 流  "), rt=rt),
    )
    assert res["status"] == "renamed"
    assert res["id"] == s.id
    assert res["name"] == "调试 SSE 流"  # trimmed

    # And the in-memory session was updated.
    assert sm.get_session(s.id).name == "调试 SSE 流"


def test_rename_does_not_clobber_other_session_fields(tmp_path):
    """A rename must not touch agent_id, message_count, or timestamps
    in unexpected ways — only name and updated_at."""
    db = SQLiteBackend(tmp_path / "agent.db")
    sm = SessionManager(sqlite=db)
    s = sm.create_session(name="orig", agent_id="agent-1")
    sm.add_message(s.id, "user", "hi", token_count=2)
    before = sm.get_session(s.id)
    before_updated_at = before.updated_at

    import time
    time.sleep(0.01)  # ensure clock moves

    sm.rename_session(s.id, "renamed")
    after = sm.get_session(s.id)
    assert after.name == "renamed"
    assert after.agent_id == "agent-1"
    assert after.message_count == 1
    assert after.updated_at >= before_updated_at
