"""Conversation API.

参考来源：OpenClaw 将所有渠道消息规范化为 conversation input，再交由 Commander 处理。
记忆召回由 Commander/AgentLoop 注入系统上下文，不能拼进用户原文。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.api.routes import runtime
from backend.api.schemas import ConversationInput
from backend.core.stream_events import set_event_sink, reset_event_sink

logger = logging.getLogger(__name__)

router = APIRouter()


# Cap how much of the quoted message we inline — a 10 KB assistant
# reply should not blow up the new prompt.  The LLM only needs the
# gist to anchor its answer; full context still lives in session.
_REFERENCE_QUOTE_MAX_CHARS = 800


def _build_referenced_prefix(rt, session_id: str | None, client_id: str | None) -> str:
    """Resolve a ``referenced_message_id`` and turn it into a quoted
    prefix for the LLM.  Returns an empty string when nothing to do.

    Contract: the client NEVER sends quoted text.  Only the id.  The
    backend looks the message up from the session manager (the
    authoritative source) and formats a clear ``[引用…]`` block.
    """
    if not client_id or not session_id or not rt.session_manager:
        return ""
    msg = rt.session_manager.find_message_by_client_id(session_id, client_id)
    if not msg:
        return ""
    role = "你" if msg.get("role") == "user" else "我"
    content = (msg.get("content") or "").strip()
    if len(content) > _REFERENCE_QUOTE_MAX_CHARS:
        content = content[:_REFERENCE_QUOTE_MAX_CHARS].rstrip() + "…"
    return f'[引用{role}之前的消息: "{content}"]\n'


def _new_user_client_id() -> str:
    """Stable id we attach to a user message so it can be referenced later."""
    return f"u-{uuid.uuid4().hex}"


def _new_assistant_client_id() -> str:
    return f"a-{uuid.uuid4().hex}"


@router.post("")
async def create_message(payload: ConversationInput, rt=Depends(runtime)) -> dict:
    rt.touch_activity(source=payload.channel)

    # Warm memory recall caches, but never prepend recall text to the user's
    # message. Doing so pollutes intent routing and can leak raw memory results.
    if rt.memory_hooks:
        try:
            await rt.memory_hooks.auto_recall(payload.message.strip())
        except Exception as exc:
            logger.warning("Memory auto-recall failed: %s", exc)

    # Session management
    session_context = ""
    session = None
    # Trust the frontend's id when supplied so a quote the user makes
    # on the message they JUST sent resolves on the same round trip.
    # Fall back to a server-generated id for non-chat callers (curl /
    # SDK / tests) that don't care about quote round-tripping.
    user_client_id = payload.client_id.strip() if payload.client_id else _new_user_client_id()
    bare_user_text = payload.message.strip()
    if rt.session_manager:
        try:
            session = rt.session_manager.get_or_create()
            # Validate the reference before doing any LLM work — bad ids
            # are a client bug, fail loud rather than silently dropping.
            if payload.referenced_message_id:
                resolved = rt.session_manager.find_message_by_client_id(
                    session.id, payload.referenced_message_id,
                )
                if not resolved:
                    raise HTTPException(
                        status_code=422,
                        detail=f"unknown referenced_message_id: {payload.referenced_message_id}",
                    )
            rt.session_manager.add_message(
                session.id, "user", bare_user_text,
                metadata={"client_id": user_client_id},
            )
            history = rt.session_manager.get_messages(session.id, limit=20)
            # Build session context from recent history
            if len(history) > 1:
                session_context = "\n".join(
                    f"[{m['role']}] {m['content'][:200]}" for m in history[-5:-1]
                )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Session context retrieval failed: %s", exc)

    # Build the LLM input.  Quote prefix only goes to the model — the
    # session already stores the bare user text so history stays clean.
    quote_prefix = _build_referenced_prefix(rt, session.id if session else None, payload.referenced_message_id)
    llm_text = f"{quote_prefix}{bare_user_text}" if quote_prefix else bare_user_text

    result = await rt.commander.handle_message(
        llm_text,
        channel=payload.channel,
        session_context=session_context,
        session_id=session.id if session else None,
    )

    # Store assistant response in session
    if rt.session_manager:
        try:
            session = session or rt.session_manager.get_or_create()
            response_text = result.get("text", "")
            rt.session_manager.add_message(
                session.id, "assistant", response_text,
                metadata={"client_id": _new_assistant_client_id(), "parent_user_id": user_client_id},
            )
        except Exception as exc:
            logger.warning("Failed to store assistant response in session: %s", exc)

    # Persist the completed turn so /api/conversations/search and downstream
    # consumers (insights, reflection) survive a backend restart.  The
    # in-memory SessionManager keeps recent context for the LLM; this
    # writes the durable history.  Each turn gets a fresh row id; the
    # session id is stored in its own column so multi-turn sessions
    # accumulate instead of colliding on the PK.
    try:
        if rt.sqlite:
            rt.sqlite.record_conversation_turn(
                channel=payload.channel,
                user_message=payload.message.strip(),
                assistant_message=result.get("text", ""),
                session_id=session.id if session else None,
            )
    except Exception:
        # Persistence MUST NOT fail the reply, but the previous "warning
        # only" pattern hid a UNIQUE-constraint-on-session-id regression
        # for two hours of testing.  Log with exc_info so the traceback
        # lands in /tmp/lxb-backend.log on every recurrence.
        logger.exception("Conversation persistence failed (turn dropped from search index)")

    # Pass through structured data so the frontend can render
    # thinking / tool calls / plan / iterations as distinct blocks.
    return {
        "status": "success",
        "result": {
            "text": result.get("text", "没有返回内容"),
            "plan": result.get("plan"),
            "tool_calls": result.get("tool_calls"),
            "iterations": result.get("iterations"),
            "elapsed_ms": result.get("elapsed_ms"),
            "run_id": result.get("run_id"),
            # SKILL.md playbooks injected on this turn (names only).
            "skill_hits": result.get("skill_hits") or [],
        },
    }


@router.post("/stream")
async def stream_message(payload: ConversationInput, request: Request, rt=Depends(runtime)) -> StreamingResponse:
    """Server-sent events flavour of ``POST /api/conversations``.

    Emits progressive events while the agent loop runs:

      event: start    — turn begun, includes matched SKILL.md names
      event: iter     — entering round N (every LLM call)
      event: tool     — a tool call resolved; payload has name + preview
      event: text     — final assistant text settled
      event: done     — full result mirrors the JSON POST endpoint

    Falls back to the same POST shape for clients that prefer one-shot:
    they can keep hitting ``/api/conversations``.  Failures during the
    stream still emit a final ``event: error`` so the UI can show the
    reason instead of a silent disconnect.
    """
    rt.touch_activity(source=payload.channel)

    if rt.memory_hooks:
        try:
            await rt.memory_hooks.auto_recall(payload.message.strip())
        except Exception as exc:
            logger.warning("Memory auto-recall failed: %s", exc)

    session_context = ""
    session = None
    # Same client_id trust contract as the POST path: when the
    # frontend hands us one we use it verbatim so a quote on the
    # in-flight message resolves immediately.  Server-generated id
    # is the fallback.
    user_client_id = payload.client_id.strip() if payload.client_id else _new_user_client_id()
    bare_user_text = payload.message.strip()
    if rt.session_manager:
        try:
            session = rt.session_manager.get_or_create()
            # Validate the reference up front, just like the POST path.
            if payload.referenced_message_id:
                resolved = rt.session_manager.find_message_by_client_id(
                    session.id, payload.referenced_message_id,
                )
                if not resolved:
                    raise HTTPException(
                        status_code=422,
                        detail=f"unknown referenced_message_id: {payload.referenced_message_id}",
                    )
            rt.session_manager.add_message(
                session.id, "user", bare_user_text,
                metadata={"client_id": user_client_id},
            )
            history = rt.session_manager.get_messages(session.id, limit=20)
            if len(history) > 1:
                session_context = "\n".join(
                    f"[{m['role']}] {m['content'][:200]}" for m in history[-5:-1]
                )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Session context retrieval failed: %s", exc)

    # Build the LLM input.  Quote prefix only goes to the model — the
    # session already stores the bare user text so history stays clean.
    quote_prefix = _build_referenced_prefix(rt, session.id if session else None, payload.referenced_message_id)
    llm_text = f"{quote_prefix}{bare_user_text}" if quote_prefix else bare_user_text

    # Bridge commander's ContextVar event sink → an asyncio.Queue this
    # generator reads from.  Using a queue (rather than an async
    # callback) lets the commander stay synchronous-ish while we yield
    # data on the HTTP side.
    queue: asyncio.Queue = asyncio.Queue()
    SENTINEL = object()

    def sink(event_type: str, ev_payload: dict) -> None:
        try:
            queue.put_nowait((event_type, ev_payload))
        except Exception:
            # never raise into commander
            pass

    async def run_commander() -> dict:
        """Run commander.handle_message with the sink bound on this task."""
        token = set_event_sink(sink)
        try:
            return await rt.commander.handle_message(
                llm_text,
                channel=payload.channel,
                session_context=session_context,
                session_id=session.id if session else None,
            )
        finally:
            reset_event_sink(token)

    async def event_stream():
        """Yield SSE-formatted bytes as commander events land."""
        # Kick the commander off; it'll publish into ``queue`` as it
        # crosses milestones.
        task = asyncio.create_task(run_commander())
        # Mirror task completion onto the queue so the consumer loop
        # exits cleanly after the final ``turn.text`` arrives.
        task.add_done_callback(lambda _t: queue.put_nowait(SENTINEL))

        result: dict | None = None
        try:
            while True:
                # If the HTTP client disconnects, abandon the loop and
                # let the background task wind down — the result still
                # lands in the queue but nobody listens.
                if await request.is_disconnected():
                    task.cancel()
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    # Heartbeat keeps proxies from closing the stream.
                    yield b": ping\n\n"
                    continue
                if item is SENTINEL:
                    break
                etype, ev_payload = item
                short = etype.split(".", 1)[-1] if "." in etype else etype
                yield (
                    f"event: {short}\n"
                    f"data: {json.dumps(ev_payload, ensure_ascii=False)}\n\n"
                ).encode("utf-8")
        finally:
            # Always await the task so it can finish + drain its
            # exception (if any) — the SSE consumer needs to see the
            # final ``done`` packet for non-error completions.
            try:
                if not task.done():
                    await task
                else:
                    # Trigger exception propagation if any.
                    task.result()
                result = task.result() if not task.cancelled() else None
            except Exception as exc:  # noqa: BLE001
                yield (
                    "event: error\n"
                    f"data: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"
                ).encode("utf-8")
                return

            if result is None:
                return

            # Persist + emit the final done frame (same shape as POST).
            if rt.session_manager:
                try:
                    s = session or rt.session_manager.get_or_create()
                    rt.session_manager.add_message(
                        s.id, "assistant", result.get("text", ""),
                        metadata={
                            "client_id": _new_assistant_client_id(),
                            "parent_user_id": user_client_id,
                        },
                    )
                except Exception as exc:
                    logger.warning("Failed to store assistant response: %s", exc)
            try:
                if rt.sqlite:
                    rt.sqlite.record_conversation_turn(
                        channel=payload.channel,
                        user_message=payload.message.strip(),
                        assistant_message=result.get("text", ""),
                        session_id=session.id if session else None,
                    )
            except Exception:
                logger.exception("Conversation persistence failed (stream path)")

            done_payload = {
                "text": result.get("text", "没有返回内容"),
                "plan": result.get("plan"),
                "tool_calls": result.get("tool_calls"),
                "iterations": result.get("iterations"),
                "elapsed_ms": result.get("elapsed_ms"),
                "run_id": result.get("run_id"),
                "skill_hits": result.get("skill_hits") or [],
            }
            yield (
                "event: done\n"
                f"data: {json.dumps(done_payload, ensure_ascii=False)}\n\n"
            ).encode("utf-8")

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # nginx-friendly: disable proxy buffering
        },
    )


@router.get("/search")
async def search_conversations(q: str = "", limit: int = 10, rt=Depends(runtime)) -> dict:
    """Full-text search across all past conversation messages (FTS5)."""
    if not q.strip():
        return {"results": [], "query": q}
    results = rt.sqlite.search_sessions(q, limit=limit)
    return {"results": results, "query": q, "count": len(results)}
