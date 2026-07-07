"""Message reference (quote / reply) — the chat core "multi-turn
deep conversation" primitive.

Contract under test:
- The client NEVER sends quoted text.  Only ``referenced_message_id``.
- The backend looks the message up from the session manager (the
  authoritative source) and prepends a "引用上文" prefix to the LLM
  input.  The session keeps the bare user text — no prefix pollution.
- Unknown id → 422 (client bug, fail loud).
- The same id used across the POST and SSE paths behaves the same.
"""

from __future__ import annotations

import asyncio

import pytest

from backend.api.routes.conversations import (
    create_message,
    stream_message,
    _build_referenced_prefix,
)
from backend.api.schemas import ConversationInput
from backend.core.session import SessionManager
from backend.memory.sqlite_backend import SQLiteBackend


# ── Stubs ───────────────────────────────────────────────────────


class _StubRequest:
    async def is_disconnected(self) -> bool:
        return False


class _FakeRuntime:
    def __init__(self, sm: SessionManager) -> None:
        self.session_manager = sm
        self.commander = None  # injected per test
        self.memory_hooks = None
        self.sqlite = None

    def touch_activity(self, source: str) -> None:
        pass


class _CapturingCommander:
    def __init__(self, reply: str = "ok") -> None:
        self.received_text: str | None = None
        self.received_session_id: str | None = None
        self.received_include_debug: bool | None = None
        self.reply = reply

    async def handle_message(
        self,
        text: str,
        channel: str = "web",
        session_context: str = "",
        session_id: str | None = None,
        include_debug: bool = False,
    ):
        self.received_text = text
        self.received_session_id = session_id
        self.received_include_debug = include_debug
        return {"text": self.reply, "tool_calls": [], "iterations": 0}


# ── SessionManager.find_message_by_client_id ───────────────────


def test_find_message_by_client_id_returns_match(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    s = sm.create_session()
    sm.add_message(s.id, "user", "first", metadata={"client_id": "u-1"})
    sm.add_message(s.id, "assistant", "reply", metadata={"client_id": "a-1"})

    found = sm.find_message_by_client_id(s.id, "u-1")
    assert found is not None
    assert found["role"] == "user"
    assert found["content"] == "first"
    assert found["client_id"] == "u-1"

    found2 = sm.find_message_by_client_id(s.id, "a-1")
    assert found2["role"] == "assistant"


def test_find_message_by_client_id_returns_none_when_missing(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    s = sm.create_session()
    sm.add_message(s.id, "user", "hi", metadata={"client_id": "u-1"})

    assert sm.find_message_by_client_id(s.id, "nope") is None
    assert sm.find_message_by_client_id("nonexistent", "u-1") is None
    assert sm.find_message_by_client_id(s.id, "") is None
    assert sm.find_message_by_client_id(s.id, None) is None


# ── _build_referenced_prefix helper ─────────────────────────────


def test_build_referenced_prefix_handles_user_and_assistant(tmp_path):
    rt = _FakeRuntime(SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db")))
    s = rt.session_manager.create_session()
    rt.session_manager.add_message(s.id, "user", "我之前问过啥", metadata={"client_id": "u-1"})
    rt.session_manager.add_message(s.id, "assistant", "你问过天气", metadata={"client_id": "a-1"})

    # Reference a user message: prefix says "[引用你之前的消息: ...]"
    user_pfx = _build_referenced_prefix(rt, s.id, "u-1")
    assert "引用你之前的消息" in user_pfx
    assert "我之前问过啥" in user_pfx
    assert user_pfx.endswith("\n")

    # Reference an assistant message: prefix says "[引用我之前的消息: ...]"
    asst_pfx = _build_referenced_prefix(rt, s.id, "a-1")
    assert "引用我之前的消息" in asst_pfx
    assert "你问过天气" in asst_pfx


def test_build_referenced_prefix_truncates_long_quotes(tmp_path):
    rt = _FakeRuntime(SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db")))
    s = rt.session_manager.create_session()
    long_text = "X" * 5000
    rt.session_manager.add_message(s.id, "user", long_text, metadata={"client_id": "u-1"})

    pfx = _build_referenced_prefix(rt, s.id, "u-1")
    # The quote should be capped to keep the prompt small.  The
    # closing "] and trailing newline come AFTER the ellipsis, so
    # we look for the ellipsis anywhere in the body and the overall
    # length cap is the actual invariant.
    assert "…" in pfx
    assert len(pfx) < 1000


def test_build_referenced_prefix_returns_empty_when_no_session_manager():
    class _BareRT:
        session_manager = None

    assert _build_referenced_prefix(_BareRT(), None, "x") == ""
    assert _build_referenced_prefix(_BareRT(), "sid", None) == ""
    assert _build_referenced_prefix(_BareRT(), "sid", "") == ""


# ── POST endpoint: reference resolution ──────────────────────────


def test_post_endpoint_injects_quote_prefix_for_known_id(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    s = sm.create_session()
    # Seed a previous turn.
    sm.add_message(s.id, "user", "上海天气", metadata={"client_id": "u-prior"})

    rt = _FakeRuntime(sm)
    rt.commander = _CapturingCommander()

    result = asyncio.run(create_message(
        ConversationInput(
            message="北京呢？",
            channel="web",
            referenced_message_id="u-prior",
        ),
        rt=rt,
    ))

    assert result["status"] == "success"
    # The LLM input got the quote prefix; the bare text is intact.
    assert rt.commander.received_text is not None
    assert rt.commander.received_text.startswith('[引用你之前的消息: "上海天气"]')
    assert "北京呢？" in rt.commander.received_text

    # The session stores the BARE user text — no prefix pollution.
    history = sm.get_history(s.id)
    user_msgs = [m for m in history if m["role"] == "user"]
    assert any(m["content"] == "北京呢？" for m in user_msgs)
    # The stored message has a client_id so the NEXT reference can find it.
    assert any(
        m.get("client_id", "").startswith("u-")
        and m.get("metadata", {}).get("client_id", "").startswith("u-")
        for m in user_msgs
    )


def test_post_endpoint_rejects_unknown_referenced_id_with_422(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    s = sm.create_session()
    sm.add_message(s.id, "user", "hi", metadata={"client_id": "u-1"})

    rt = _FakeRuntime(sm)
    rt.commander = _CapturingCommander()

    with pytest.raises(Exception) as ei:
        asyncio.run(create_message(
            ConversationInput(
                message="continuation",
                channel="web",
                referenced_message_id="u-DOES-NOT-EXIST",
            ),
            rt=rt,
        ))
    # 422 carries a useful message that names the bad id.
    detail = getattr(ei.value, "detail", str(ei.value))
    assert "422" in str(ei.value) or "unknown" in detail.lower()
    assert "u-DOES-NOT-EXIST" in detail

    # The bad request did NOT call the LLM.
    assert rt.commander.received_text is None


def test_post_endpoint_without_reference_works_unchanged(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    rt = _FakeRuntime(sm)
    rt.commander = _CapturingCommander()

    asyncio.run(create_message(
        ConversationInput(message="hello", channel="web"),
        rt=rt,
    ))

    # No quote prefix, just the bare text.
    assert rt.commander.received_text == "hello"


# ── SSE endpoint: same contract ─────────────────────────────────


def test_sse_endpoint_injects_quote_prefix_for_known_id(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    s = sm.create_session()
    sm.add_message(s.id, "user", "上海天气", metadata={"client_id": "u-prior"})

    rt = _FakeRuntime(sm)
    rt.commander = _CapturingCommander(reply="上海晴")

    resp = asyncio.run(stream_message(
        ConversationInput(
            message="北京呢？",
            channel="web",
            referenced_message_id="u-prior",
        ),
        request=_StubRequest(),
        rt=rt,
    ))

    # The route returned a streaming response — drain it to drive the
    # async generator that actually invokes the LLM.  Just consume the
    # bytes; we only care that the commander saw the prefixed text.
    async def _drain():
        async for _ in resp.body_iterator:
            pass

    asyncio.run(_drain())

    # The LLM input was prefixed — verified through the captured commander.
    assert rt.commander.received_text is not None
    assert rt.commander.received_text.startswith('[引用你之前的消息: "上海天气"]')
    assert "北京呢？" in rt.commander.received_text
    assert resp.media_type == "text/event-stream"


def test_sse_endpoint_rejects_unknown_referenced_id_with_422(tmp_path):
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    s = sm.create_session()
    sm.add_message(s.id, "user", "hi", metadata={"client_id": "u-1"})

    rt = _FakeRuntime(sm)
    rt.commander = _CapturingCommander()

    with pytest.raises(Exception) as ei:
        asyncio.run(stream_message(
            ConversationInput(
                message="continuation",
                channel="web",
                referenced_message_id="u-missing",
            ),
            request=_StubRequest(),
            rt=rt,
        ))
    assert "422" in str(ei.value) or "unknown" in str(getattr(ei.value, "detail", ei.value)).lower()
    assert rt.commander.received_text is None


# ── Stable client_id round-trip ─────────────────────────────────


def test_get_history_exposes_client_id_for_reference_lookup(tmp_path):
    """The history endpoint must return client_id so the frontend can
    store it and reference messages in future turns."""
    sm = SessionManager(sqlite=SQLiteBackend(tmp_path / "agent.db"))
    s = sm.create_session()
    sm.add_message(s.id, "user", "hi", metadata={"client_id": "u-roundtrip"})
    sm.add_message(s.id, "assistant", "hello", metadata={"client_id": "a-roundtrip"})

    history = sm.get_history(s.id)
    user_msg = next(m for m in history if m["role"] == "user")
    asst_msg = next(m for m in history if m["role"] == "assistant")
    assert user_msg["client_id"] == "u-roundtrip"
    assert asst_msg["client_id"] == "a-roundtrip"

    # And the lookup-by-id path closes the loop: a reference against
    # the id we just hydrated from history must succeed.
    found = sm.find_message_by_client_id(s.id, user_msg["client_id"])
    assert found is not None
    assert found["content"] == "hi"
