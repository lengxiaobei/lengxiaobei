"""SSE behaviour for /api/conversations/stream.

The streaming route is the same conversation path with progressive
event emission.  These tests pin the *protocol* (event names,
ordering, content type, disconnect handling) — not the underlying
commander logic, which is already covered elsewhere.

We exercise the route directly with a stub runtime, since the
production FastAPI app requires a real RuntimeContext (DB / skill
library / dispatcher) that this unit test doesn't need.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from backend.api.routes.conversations import stream_message
from backend.api.schemas import ConversationInput
from backend.core.stream_events import emit_stream_event


# ── Minimal request stub ────────────────────────────────────────
# The route only needs ``is_disconnected()`` and that's it.  We
# return False by default and a flag-controlled True to test
# cancellation.


class _StubRequest:
    def __init__(self, disconnect: bool = False) -> None:
        self._disconnect = disconnect

    async def is_disconnected(self) -> bool:  # noqa: D401 — FastAPI shape
        return self._disconnect


# ── Stubs for the runtime surface the stream route touches ──────


class _MemoryHooks:
    async def auto_recall(self, message: str):
        return []


class _Session:
    id = "sess-stream-test"


class _SessionManager:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def get_or_create(self) -> _Session:
        return _Session()

    def add_message(self, session_id: str, role: str, content: str, metadata: dict | None = None) -> None:
        self.messages.append({"role": role, "content": content, "metadata": metadata or {}})

    def get_messages(self, session_id: str, limit: int = 20):
        return self.messages[-limit:]


class _FakeRuntime:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.memory_hooks = _MemoryHooks()
        self.session_manager = _SessionManager()
        self.commander = None  # injected by each test
        self.sqlite = None  # no persistence in unit test
        self.data_dir = data_dir or Path("/tmp/lengxiaobei-stream-test-data")
        self.events: list[dict[str, Any]] = []

    def touch_activity(self, source: str) -> None:
        self.source = source

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append({"type": event_type, "payload": payload})


# ── Commander stub that emits stream events ─────────────────────


class _EventCommander:
    """A drop-in commander that publishes a scripted event sequence.

    The events go through the real ``emit_stream_event`` so the
    route's sink binding (set in ``run_commander``) receives them
    exactly like production code paths would.
    """

    def __init__(self, events: list[tuple[str, dict[str, Any]]] | None = None,
                 result: dict[str, Any] | None = None,
                 sleep: float = 0.0) -> None:
        # Default events leave out `turn.start` so the stub's fallback
        # synthesises one carrying the actual user text — that matches
        # what production does and keeps the test honest about routing.
        self.events = events or [
            ("turn.tool", {"name": "web_fetch", "args_preview": "{'url':'x'}",
                            "ok": True, "elapsed_ms": 42.0, "result_preview": "ok"}),
            ("turn.text", {"text": "the answer", "iterations": 1}),
        ]
        self.result = result or {
            "text": "the answer",
            "plan": {"intent": "chat", "tool": None, "args": {}, "reason": "test"},
            "tool_calls": [],
            "iterations": 1,
            "elapsed_ms": 12.3,
            "run_id": "run-xyz",
            "skill_hits": ["weather"],
        }
        self.sleep = sleep
        self.handled: list[tuple[str, str, str]] = []
        self.session_context_seen: str | None = None

    async def handle_message(self, text: str, channel: str = "web", session_context: str = "", session_id: str | None = None, include_debug: bool = False) -> dict[str, Any]:
        self.handled.append((text, channel, session_context))
        self.session_context_seen = session_context
        self.session_id_seen = session_id
        self.include_debug_seen = include_debug
        # Mirror production: turn.start only carries the user-visible
        # text. Internal skill matching must not leak into the public
        # streaming protocol.
        emit_stream_event("turn.start", {
            "text": text[:200],
        })
        for etype, payload in self.events:
            if self.sleep:
                await asyncio.sleep(self.sleep)
            emit_stream_event(etype, payload)
        return self.result


def _fast_research_result() -> dict[str, Any]:
    return {
        "text": "挑这 5 条值得关注的 AI 资讯。",
        "inline_answer": True,
        "plan": {"intent": "fast_research", "tool": None, "args": {}, "reason": "test"},
        "task_contract": {"kind": "research"},
        "task_assessment": {"status": "completed", "evidence": {"web_queries": ["https://example.com/feed.xml"]}},
        "task_run": {
            "id": "run-research",
            "session_id": "sess-stream-test",
            "kind": "research",
            "status": "completed",
            "evidence": {"web_queries": ["https://example.com/feed.xml"]},
        },
        "tool_calls": [
            {"name": "web_fetch", "args": {"url": "https://example.com/feed.xml"}, "result": "<rss>raw</rss>"},
        ],
        "iterations": 0,
        "elapsed_ms": 3.0,
        "run_id": "run-research",
        "skill_hits": [],
    }


# ── SSE frame parser (test-local; production uses client.ts) ─────


def _parse_sse_bytes(raw: bytes) -> list[tuple[str, dict[str, Any]]]:
    """Decode an SSE response body into (event_name, payload) tuples."""
    out: list[tuple[str, dict[str, Any]]] = []
    text = raw.decode("utf-8")
    for frame in text.split("\n\n"):
        if not frame.strip():
            continue
        event_name: str | None = None
        data_lines: list[str] = []
        for line in frame.split("\n"):
            if not line or line.startswith(":"):
                continue
            sep = line.find(":")
            if sep == -1:
                continue
            field = line[:sep].strip()
            value = line[sep + 1:]
            if value.startswith(" "):
                value = value[1:]
            if field == "event":
                event_name = value
            elif field == "data":
                data_lines.append(value)
        if event_name is None:
            continue
        data_text = "\n".join(data_lines)
        if not data_text:
            payload: dict[str, Any] = {}
        else:
            try:
                payload = json.loads(data_text)
            except json.JSONDecodeError:
                payload = {"raw": data_text}
        out.append((event_name, payload))
    return out


# ── Tests ───────────────────────────────────────────────────────


async def _drain_stream(resp) -> bytes:
    """Concatenate the SSE body into a single bytes blob."""
    chunks: list[bytes] = []
    async for chunk in resp.body_iterator:
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        chunks.append(chunk)
    return b"".join(chunks)


def test_stream_endpoint_emits_event_sequence_in_order():
    rt = _FakeRuntime()
    rt.commander = _EventCommander()
    request = _StubRequest()

    resp = asyncio.run(
        stream_message(ConversationInput(message="北京今天天气怎么样", channel="web"),
                       request=request, rt=rt)
    )

    assert resp.media_type == "text/event-stream"
    assert resp.headers.get("cache-control") == "no-cache"
    assert resp.headers.get("x-accel-buffering") == "no"

    raw = asyncio.run(_drain_stream(resp))
    events = _parse_sse_bytes(raw)
    assert rt.commander.include_debug_seen is False

    # Order: start, step, text, done (or no step/text, but done last).
    # LLM round/phase internals stay out of the public stream.
    names = [n for n, _ in events]
    assert names[0] == "start"
    assert "iteration" not in names
    assert "step" in names
    assert "text" in names
    assert names[-1] == "done"

    # start carries the user text (truncated to 200 chars like production)
    # without leaking internal skill matching details.
    start_payload = next(p for n, p in events if n == "start")
    assert start_payload["text"] == "北京今天天气怎么样"
    assert "matched_skills" not in start_payload

    # Internal turn.tool events are projected to product-safe step events.
    assert "tool" not in names
    step_payload = next(p for n, p in events if n == "step")
    assert step_payload == {"ok": True}

    # text payload is the final reply
    text_payload = next(p for n, p in events if n == "text")
    assert text_payload["text"] == "the answer"

    # done payload is the full result — frontend can use it as
    # drop-in for the one-shot POST shape
    done_payload = next(p for n, p in events if n == "done")
    assert done_payload["text"] == "the answer"
    assert "iterations" not in done_payload
    assert "elapsed_ms" not in done_payload
    assert "run_id" not in done_payload
    assert "skill_hits" not in done_payload
    assert "plan" not in done_payload


def test_stream_endpoint_passes_session_context_to_commander():
    rt = _FakeRuntime()
    rt.session_manager.add_message("sess-stream-test", "user", "上一轮提问")
    rt.session_manager.add_message("sess-stream-test", "assistant", "上一轮回答")
    rt.commander = _EventCommander()
    request = _StubRequest()

    resp = asyncio.run(
        stream_message(ConversationInput(message="追问", channel="web"),
                       request=request, rt=rt)
    )
    asyncio.run(_drain_stream(resp))

    assert rt.commander.session_context_seen is not None
    assert "上一轮提问" in rt.commander.session_context_seen
    assert "上一轮回答" in rt.commander.session_context_seen


def test_stream_endpoint_persists_structured_assistant_metadata():
    result = {
        "text": "读完了",
        "plan": {
            "intent": "local_file_read",
            "tool": "filesystem_read",
            "args": {"path": "backend/core/commander.py"},
            "reason": "用户请求读取明确本地文件",
        },
        "task_contract": {
            "objective": "看下 backend/core/commander.py",
            "kind": "local_work",
            "capabilities": ["local_work"],
            "requires_tools": True,
            "artifact_expected": False,
            "verification_required": False,
            "browser_expected": False,
            "acceptance_checks": ["读取明确路径或文件名，并把内容/摘要直接返回给用户"],
            "preferred_tools": ["filesystem_read"],
            "reason": "user expects local file or artifact work",
        },
        "task_assessment": {
            "status": "completed",
            "productive": True,
            "reason": "work completed",
            "evidence": {
                "tools_used": ["filesystem_read"],
                "files_read": ["backend/core/commander.py"],
                "files_changed": [],
                "commands_run": [],
                "web_queries": [],
                "browser_actions": [],
                "artifacts": [],
                "verification": [],
                "failures": [],
            },
        },
        "task_run": {
            "id": "run-stream-structured",
            "kind": "local_work",
            "status": "completed",
            "evidence": {"files_read": ["backend/core/commander.py"]},
            "artifacts": [],
            "verification": {"status": "not_required", "checks": []},
            "failure": None,
            "next_actions": [],
            "user_result": "读完了",
        },
        "tool_calls": [
            {"name": "filesystem_read", "args": {"path": "backend/core/commander.py"}, "result": "ok"},
        ],
        "iterations": 0,
        "elapsed_ms": 3.0,
        "run_id": "run-stream-structured",
        "skill_hits": [],
    }
    rt = _FakeRuntime()
    rt.commander = _EventCommander(events=[("turn.text", {"text": "读完了"})], result=result)
    request = _StubRequest()

    resp = asyncio.run(
        stream_message(ConversationInput(message="看下 backend/core/commander.py", channel="web"),
                       request=request, rt=rt)
    )
    asyncio.run(_drain_stream(resp))

    assistant = [m for m in rt.session_manager.messages if m["role"] == "assistant"][-1]
    meta = assistant["metadata"]
    assert "plan" not in meta
    assert "task_contract" not in meta
    assert "task_assessment" not in meta
    assert meta["task_run"]["evidence"]["files_read"] == ["backend/core/commander.py"]
    assert "tool_calls" not in meta
    assert "run_id" not in meta


def test_stream_endpoint_hides_fast_research_task_surface():
    rt = _FakeRuntime()
    rt.commander = _EventCommander(
        events=[
            ("turn.tool", {"name": "web_fetch", "ok": True}),
            ("turn.text", {"text": "挑这 5 条值得关注的 AI 资讯。"}),
        ],
        result=_fast_research_result(),
    )
    request = _StubRequest()

    resp = asyncio.run(
        stream_message(ConversationInput(message="查一下今天最新 AI 资讯", channel="web"),
                       request=request, rt=rt)
    )
    raw = asyncio.run(_drain_stream(resp))
    events = _parse_sse_bytes(raw)
    done_payload = next(p for n, p in events if n == "done")
    assistant = [m for m in rt.session_manager.messages if m["role"] == "assistant"][-1]
    meta = assistant["metadata"]

    assert "plan" not in done_payload
    assert "task_contract" not in done_payload
    assert "task_assessment" not in done_payload
    assert done_payload["task_run"] is None
    assert "tool_calls" not in done_payload
    assert "task_contract" not in meta
    assert "task_assessment" not in meta
    assert meta["task_run"] is None
    assert "tool_calls" not in meta


def test_stream_endpoint_cancels_on_client_disconnect():
    """If the HTTP client goes away mid-stream, the generator should
    stop pulling events and the underlying task should be cancelled."""
    rt = _FakeRuntime()
    rt.commander = _EventCommander(sleep=0.05)
    request = _StubRequest(disconnect=False)

    resp = asyncio.run(
        stream_message(ConversationInput(message="abort me", channel="web"),
                       request=request, rt=rt)
    )

    # Drain one event, then signal disconnect
    chunks: list[bytes] = []
    gen = resp.body_iterator
    cancellation_observed = False

    async def _drain_then_disconnect():
        nonlocal cancellation_observed
        # Pull the first chunk
        try:
            first = await gen.__anext__()
        except StopAsyncIteration:
            return
        chunks.append(first if isinstance(first, bytes) else first.encode("utf-8"))
        # Flip the disconnect flag — next loop iteration will see it
        request._disconnect = True
        try:
            async for chunk in gen:
                chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
        except asyncio.CancelledError:
            # Route cancels the underlying task when the client goes
            # away — the cancellation propagates out of the generator.
            # That's the expected signal that disconnect handling fired.
            cancellation_observed = True
            raise

    try:
        asyncio.run(_drain_then_disconnect())
    except asyncio.CancelledError:
        cancellation_observed = True

    # The route should have observed the disconnect and cancelled the task.
    assert cancellation_observed, "expected client disconnect to cancel the stream"

    # We should NOT receive a done frame after disconnect.
    raw = b"".join(chunks)
    assert b"event: done" not in raw
    # But we should at least have received *some* event (the start frame)
    assert b"event: start" in raw


def test_stream_endpoint_handles_commander_exception(tmp_path):
    """If the commander raises, the stream should emit a final error
    frame so the UI can close the draft instead of a silent hang."""
    class _BoomCommander:
        async def handle_message(self, text, channel="web", session_context="", session_id=None, include_debug=False):
            raise RuntimeError("model went away")

    rt = _FakeRuntime(data_dir=tmp_path)
    rt.commander = _BoomCommander()
    request = _StubRequest()

    resp = asyncio.run(
        stream_message(ConversationInput(message="boom", channel="web"),
                       request=request, rt=rt)
    )
    raw = asyncio.run(_drain_stream(resp))
    events = _parse_sse_bytes(raw)

    names = [n for n, _ in events]
    assert names[-1] == "error"
    error_payload = events[-1][1]
    assert "执行中断" in error_payload["error"]
    assert "model went away" not in error_payload["error"]
    lines = (tmp_path / "failure_events.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["source"] == "stream_error"
    assert event["session_id"] == "sess-stream-test"
    assert "stream_error" in event["user_signal"]
    assert "boom" in event["user_signal"]
    assert "model went away" in event["assistant_text"]
    assert rt.events[-1]["type"] == "failure_event.recorded"
    assert rt.events[-1]["payload"]["auto"] is True
    assert rt.events[-1]["payload"]["failure_class"] == "stream_broken"


def test_stream_endpoint_skips_done_when_text_event_carries_final_text():
    """`turn.text` arrives with the final reply; `done` mirrors the
    commander's result.  The frontend can hydrate the bubble from
    either, but the route must NOT drop the final text if the
    commander already emitted it via a stream event AND its result."""
    rt = _FakeRuntime()
    rt.commander = _EventCommander(
        events=[
            ("turn.start", {"text": "q"}),
            ("turn.text", {"text": "final answer", "iterations": 1}),
        ],
        result={
            "text": "final answer",
            "plan": {"intent": "chat", "tool": None, "args": {}, "reason": "test"},
            "tool_calls": [],
            "iterations": 1,
            "elapsed_ms": 12.3,
            "run_id": "run-xyz",
            "skill_hits": [],
        },
    )
    request = _StubRequest()

    resp = asyncio.run(
        stream_message(ConversationInput(message="q", channel="web"),
                       request=request, rt=rt)
    )
    raw = asyncio.run(_drain_stream(resp))
    events = _parse_sse_bytes(raw)
    text_events = [p for n, p in events if n == "text"]
    done_events = [p for n, p in events if n == "done"]
    assert text_events and text_events[0]["text"] == "final answer"
    assert done_events and done_events[0]["text"] == "final answer"


def test_stream_endpoint_skips_persistence_on_cancel():
    """When the client disconnects mid-stream, the route must NOT
    persist a turn (no user→assistant row, no session message) — the
    user explicitly stopped, so writing a half-baked entry would
    pollute the search index and the session timeline.
    """
    from backend.memory.sqlite_backend import SQLiteBackend

    sqlite = SQLiteBackend("/tmp/lxb-cancel-test.db")
    persist_calls: list[dict] = []

    def fake_record(channel, user_message, assistant_message, session_id=None):
        persist_calls.append({
            "channel": channel, "user": user_message,
            "assistant": assistant_message, "session_id": session_id,
        })
        return sqlite.record_conversation_turn(
            channel=channel, user_message=user_message,
            assistant_message=assistant_message, session_id=session_id,
        )

    rt = _FakeRuntime()
    rt.commander = _EventCommander(sleep=0.05)
    rt.session_manager.add_message("sess-cancel", "user", "what's the weather")
    rt.sqlite = type("R", (), {"record_conversation_turn": staticmethod(fake_record)})()
    request = _StubRequest()

    resp = asyncio.run(
        stream_message(ConversationInput(message="abort me", channel="web"),
                       request=request, rt=rt)
    )

    chunks: list[bytes] = []
    gen = resp.body_iterator

    async def _drain_then_disconnect():
        # Pull the first chunk, then disconnect
        try:
            first = await gen.__anext__()
        except StopAsyncIteration:
            return
        chunks.append(first if isinstance(first, bytes) else first.encode("utf-8"))
        request._disconnect = True
        try:
            async for chunk in gen:
                chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
        except asyncio.CancelledError:
            raise

    try:
        asyncio.run(_drain_then_disconnect())
    except asyncio.CancelledError:
        pass

    # Persistence is the critical invariant — must NOT have been called.
    assert persist_calls == [], f"expected no persistence on cancel, got {persist_calls}"
    # And the session should hold only user messages — no assistant
    # reply from the cancelled commander, which would otherwise leak a
    # half-written turn into the multi-turn history.
    session_msgs = rt.session_manager.get_messages("sess-cancel", limit=20)
    assert all(m["role"] == "user" for m in session_msgs)
    assert not any(m["role"] == "assistant" for m in session_msgs)
    # No 'done' frame must have reached the client
    assert b"event: done" not in b"".join(chunks)
