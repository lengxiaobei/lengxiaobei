"""Conversation API for chat turns, streaming, and failure feedback.

Memory recall is injected by Commander as system context, not spliced into the
user's text.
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
from backend.api.schemas import ConversationInput, FailureFeedbackInput
from backend.core.failure_event import (
    FailureEvent,
    FailureEventJournal,
    classify_failure_event,
    repair_task_for_failure,
    regression_test_for_failure,
    verification_for_failure_class,
)
from backend.core.stream_events import set_event_sink, reset_event_sink
from backend.core.turn_result import EMPTY_ASSISTANT_REPLY, public_turn_result

logger = logging.getLogger(__name__)

router = APIRouter()


_FAILURE_USER_GOAL_MAX_CHARS = 120


def _resolve_session(rt: Any, session_id: str | None):
    """Resolve the target chat session for a turn.

    Web clients send ``session_id`` explicitly so a tab or stale global active
    marker cannot route a message into the wrong context.  Legacy callers that
    omit it keep the old active-session behavior.
    """
    if not rt.session_manager:
        return None
    sid = (session_id or "").strip()
    if sid:
        if hasattr(rt.session_manager, "get_session"):
            session = rt.session_manager.get_session(sid)
            if not session:
                raise HTTPException(status_code=404, detail=f"session not found: {sid}")
            if getattr(session, "archived", False):
                raise HTTPException(status_code=409, detail=f"session archived: {sid}")
        else:
            session = rt.session_manager.get_or_create(sid)
        return session
    return rt.session_manager.get_or_create()


def _new_user_client_id() -> str:
    """Stable id we attach to a user message for history round-trips."""
    return f"u-{uuid.uuid4().hex}"


def _new_assistant_client_id() -> str:
    return f"a-{uuid.uuid4().hex}"


def _compact_failure_user_signal(payload: FailureFeedbackInput) -> str:
    signal = (payload.user_signal or payload.source).strip()
    user_text = " ".join((payload.user_text or "").split())
    if not user_text:
        return signal
    if len(user_text) > _FAILURE_USER_GOAL_MAX_CHARS:
        user_text = user_text[:_FAILURE_USER_GOAL_MAX_CHARS].rstrip() + "..."
    return f"{signal}; user_goal={user_text}"


def _assistant_message_metadata(result: dict[str, Any]) -> dict[str, Any]:
    """Persist structured turn data so refreshed chat history keeps evidence."""
    public = public_turn_result(result, default_text=EMPTY_ASSISTANT_REPLY)
    return {
        "client_id": _new_assistant_client_id(),
        "task_run": public.get("task_run"),
    }


def _user_message_metadata(client_id: str, display_text: str | None = None) -> dict[str, str]:
    metadata = {"client_id": client_id}
    display = (display_text or "").strip()
    if display:
        metadata["display_text"] = display
    return metadata


def _turn_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "to_public_dict"):
        data = value.to_public_dict()
        return data if isinstance(data, dict) else {}
    return {}


def _turn_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _public_stream_event_payload(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Return the frontend-safe payload for an in-flight SSE event."""
    if event_type == "turn.tool":
        return {"ok": payload.get("ok") is not False}
    return payload


def _public_stream_event_name(event_type: str) -> str:
    """Return the frontend event name for an internal commander event."""
    if event_type == "turn.tool":
        return "step"
    return event_type.split(".", 1)[-1] if "." in event_type else event_type


def _auto_failure_source(result: dict[str, Any]) -> str:
    task_run = _turn_mapping(result.get("task_run"))
    if not task_run:
        return ""
    status = str(task_run.get("status") or "")
    failure = _turn_mapping(task_run.get("failure"))
    verification = _turn_mapping(task_run.get("verification"))
    evidence = _turn_mapping(task_run.get("evidence"))
    failure_category = str(failure.get("category") or "").lower()
    reason = " ".join(
        str(part or "")
        for part in (
            failure.get("summary"),
            verification.get("summary"),
        )
    ).lower()

    if status not in {"blocked", "failed", "completed_unverified", "stalled", "incomplete"}:
        return ""
    if status == "completed_unverified" or failure_category == "completed_unverified":
        return "verification_missing"
    if failure_category == "stalled" or "no tool" in reason or "no tool was executed" in reason:
        return "no_tool_call"
    if _turn_list(evidence.get("failures")) or ("tool" in reason and "fail" in reason):
        return "tool_error"
    return "didnt_act"


def _failure_event_payload(event: FailureEvent, *, auto: bool) -> dict[str, Any]:
    """Build the internal learning payload for a persisted FailureEvent."""
    classification = classify_failure_event(event)
    repair_task = repair_task_for_failure(event, classification)
    return {
        "id": event.id,
        "source": event.source,
        "session_id": event.session_id,
        "message_id": event.message_id,
        "suspected_area": event.suspected_area,
        "severity": event.severity,
        "failure_class": classification.failure_class,
        "suspected_owner": classification.suspected_owner,
        "verification_command": verification_for_failure_class(classification.failure_class),
        "repair_task": repair_task,
        "regression_test": regression_test_for_failure(classification),
        "actionable": classification.actionable,
        "auto": auto,
    }


def _record_task_failure_event(
    rt: Any,
    *,
    result: dict[str, Any],
    user_text: str,
    session_id: str,
) -> None:
    """Persist failed/blocked task attempts as self-improvement evidence."""
    source = _auto_failure_source(result)
    if not source:
        return

    task_run = _turn_mapping(result.get("task_run"))
    failure = _turn_mapping(task_run.get("failure"))
    verification = _turn_mapping(task_run.get("verification"))
    status = str(task_run.get("status") or source)
    reason = str(
        failure.get("summary")
        or verification.get("summary")
        or "task did not complete with verifiable evidence"
    )
    objective = str(task_run.get("objective") or user_text).strip()
    message_id = str(task_run.get("id") or "")
    user_signal = f"auto_task_failure status={status}; objective={objective}; reason={reason}"

    try:
        journal = FailureEventJournal(rt.data_dir / "failure_events.jsonl")
        event = journal.append(
            source=source,
            session_id=session_id,
            message_id=message_id,
            user_signal=user_signal,
            assistant_text=str(result.get("text") or ""),
        )
        try:
            rt.emit("failure_event.recorded", _failure_event_payload(event, auto=True))
        except Exception:
            logger.debug("Runtime did not accept automatic failure_event.recorded", exc_info=True)
    except Exception:
        logger.exception("Automatic FailureEvent persistence failed")


def _record_stream_error_event(
    rt: Any,
    *,
    exc: Exception,
    user_text: str,
    session_id: str,
) -> None:
    """Persist streaming failures so disconnects/errors can become regressions."""
    data_dir = getattr(rt, "data_dir", None)
    if data_dir is None:
        return
    try:
        journal = FailureEventJournal(data_dir / "failure_events.jsonl")
        event = journal.append(
            source="stream_error",
            session_id=session_id,
            message_id="",
            user_signal=f"stream_error; user_goal={user_text[:_FAILURE_USER_GOAL_MAX_CHARS]}",
            assistant_text=str(exc),
        )
        try:
            rt.emit("failure_event.recorded", _failure_event_payload(event, auto=True))
        except Exception:
            logger.debug("Runtime did not accept stream failure_event.recorded", exc_info=True)
    except Exception:
        logger.exception("Automatic stream FailureEvent persistence failed")


def _record_turn_exception_event(
    rt: Any,
    *,
    exc: Exception,
    user_text: str,
    session_id: str,
) -> None:
    """Persist non-stream turn crashes as learning evidence."""
    data_dir = getattr(rt, "data_dir", None)
    if data_dir is None:
        return
    try:
        journal = FailureEventJournal(data_dir / "failure_events.jsonl")
        event = journal.append(
            source="turn_exception",
            session_id=session_id,
            message_id="",
            user_signal=f"turn_exception; user_goal={user_text[:_FAILURE_USER_GOAL_MAX_CHARS]}",
            assistant_text=str(exc),
        )
        try:
            rt.emit("failure_event.recorded", _failure_event_payload(event, auto=True))
        except Exception:
            logger.debug("Runtime did not accept turn failure_event.recorded", exc_info=True)
    except Exception:
        logger.exception("Automatic turn FailureEvent persistence failed")


def _turn_exception_reply() -> str:
    return (
        "这轮执行中断了，没有形成可用结果。"
        "可以直接重试；如果还不行，把目标拆成更小一步再执行。"
    )


def _stream_exception_payload() -> dict[str, str]:
    return {"error": _turn_exception_reply()}


def _build_session_context(history: list[dict[str, Any]]) -> str:
    """Build compact recent context, including the latest local artifact.

    The plain message snippets keep conversational continuity.  The
    structured artifact line lets follow-up turns like "把刚才那个改快点"
    target the exact local file without making the LLM guess from prose.
    """
    if len(history) <= 1:
        return ""

    lines = [
        f"[{m.get('role')}] {str(m.get('content') or '')[:200]}"
        for m in history[-5:-1]
    ]
    artifact = _latest_local_artifact_context(history[:-1])
    if artifact:
        lines.append(f"[recent_local_artifact] {json.dumps(artifact, ensure_ascii=False)}")
    return "\n".join(line for line in lines if line.strip())


def _latest_local_artifact_context(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    for message in reversed(history):
        if message.get("role") != "assistant":
            continue
        meta = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        task_run_context = _local_artifact_context_from_task_run(meta.get("task_run"))
        if task_run_context:
            return task_run_context
    return None


def _local_artifact_context_from_task_run(task_run_value: Any) -> dict[str, Any] | None:
    task_run = _turn_mapping(task_run_value)
    if task_run.get("kind") != "local_artifact":
        return None
    artifacts = task_run.get("artifacts")
    if not isinstance(artifacts, list):
        return None
    path = _primary_artifact_path_from_task_run(artifacts)
    if not path:
        return None
    return {
        "intent": "local_markdown_artifact" if path.lower().endswith((".md", ".markdown")) else "local_html_artifact",
        "title": _artifact_title_from_task_run(task_run, path),
        "kind": _artifact_kind_from_path(path),
        "path": path,
        "launcher_path": _launcher_path_from_task_run(artifacts),
        "open_after_create": False,
    }


def _primary_artifact_path_from_task_run(artifacts: list[Any]) -> str:
    fallback = ""
    for artifact in artifacts:
        item = artifact if isinstance(artifact, dict) else {}
        path = str(item.get("path") or "").strip()
        if not path:
            continue
        kind = str(item.get("kind") or "").strip().lower()
        lower = path.lower()
        if kind in {"image", "launcher"} or _is_launcher_path(path):
            continue
        if lower.endswith((".html", ".htm", ".md", ".markdown")):
            return path
        fallback = fallback or path
    return fallback


def _launcher_path_from_task_run(artifacts: list[Any]) -> str:
    for artifact in artifacts:
        item = artifact if isinstance(artifact, dict) else {}
        path = str(item.get("path") or "").strip()
        kind = str(item.get("kind") or "").strip().lower()
        if path and (kind == "launcher" or _is_launcher_path(path)):
            return path
    return ""


def _artifact_title_from_task_run(task_run: dict[str, Any], path: str) -> str:
    objective = str(task_run.get("objective") or "").strip()
    if objective and len(objective) <= 40:
        return objective
    normalized = path.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    file_name = parts[-1] if parts else "冷小北小工具"
    if file_name == "index.html" and len(parts) >= 2:
        return parts[-2]
    return file_name.rsplit(".", 1)[0] or "冷小北小工具"


def _artifact_kind_from_path(path: str) -> str:
    lower = path.lower()
    if lower.endswith((".md", ".markdown")):
        return "markdown"
    if lower.endswith((".html", ".htm")):
        return "html"
    return "generic"


def _is_launcher_path(path: str) -> bool:
    lower = path.replace("\\", "/").lower()
    return lower.endswith(".command") or lower.endswith(".app") or ".app/" in lower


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
    # Trust the frontend's id when supplied so refreshed history keeps
    # the same id as the optimistic placeholder. Fall back to a
    # server-generated id for non-chat callers.
    user_client_id = payload.client_id.strip() if payload.client_id else _new_user_client_id()
    bare_user_text = payload.message.strip()
    if rt.session_manager:
        try:
            session = _resolve_session(rt, payload.session_id)
            rt.session_manager.add_message(
                session.id, "user", bare_user_text,
                metadata=_user_message_metadata(user_client_id, payload.display_text),
            )
            if hasattr(rt.session_manager, "get_history"):
                history = rt.session_manager.get_history(session.id, limit=20)
            else:
                history = rt.session_manager.get_messages(session.id, limit=20)
            session_context = _build_session_context(history)
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Session context retrieval failed: %s", exc)

    try:
        result = await rt.commander.handle_message(
            bare_user_text,
            channel=payload.channel,
            session_context=session_context,
            session_id=session.id if session else None,
            include_debug=False,
        )
        _record_task_failure_event(
            rt,
            result=result,
            user_text=bare_user_text,
            session_id=session.id if session else "",
        )
    except Exception as exc:
        logger.exception("Conversation turn failed")
        _record_turn_exception_event(
            rt,
            exc=exc,
            user_text=bare_user_text,
            session_id=session.id if session else "",
        )
        result = {"text": _turn_exception_reply(), "inline_answer": True}

    # Store assistant response in session
    if rt.session_manager:
        try:
            session = session or _resolve_session(rt, payload.session_id)
            response_text = result.get("text", "")
            rt.session_manager.add_message(
                session.id, "assistant", response_text,
                metadata=_assistant_message_metadata(result),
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

    # Return only the adapter-facing product result. Debug fields stay out of
    # the normal conversation route.
    return {
        "status": "success",
        "result": public_turn_result(result, default_text=EMPTY_ASSISTANT_REPLY),
    }


@router.post("/failure-events")
async def record_failure_event(payload: FailureFeedbackInput, rt=Depends(runtime)) -> dict:
    """Record user-visible failure feedback for later self-improvement."""
    journal = FailureEventJournal(rt.data_dir / "failure_events.jsonl")
    event = journal.append(
        source=payload.source,
        session_id=payload.session_id or "",
        message_id=payload.message_id or "",
        user_signal=_compact_failure_user_signal(payload),
        assistant_text=payload.assistant_text,
    )
    try:
        rt.emit("failure_event.recorded", _failure_event_payload(event, auto=False))
    except Exception:
        logger.debug("Runtime did not accept failure_event.recorded", exc_info=True)
    return {"ok": True}


@router.post("/stream")
async def stream_message(payload: ConversationInput, request: Request, rt=Depends(runtime)) -> StreamingResponse:
    """Server-sent events flavour of ``POST /api/conversations``.

    Emits progressive product events while the agent loop runs:

      event: start    — turn begun with the user-visible text
      event: progress — a user-facing work status changed
      event: step     — one backend step completed; payload is redacted
      event: text     — final assistant text settled
      event: done     — full result mirrors the JSON POST endpoint

    Falls back to the same POST shape for clients that prefer one-shot:
    they can keep hitting ``/api/conversations``.  Failures during the
    stream still emit a final ``event: error`` so the UI can close the
    draft without exposing raw exception text.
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
    # frontend hands us one we use it verbatim for stable history ids.
    # Server-generated id is the fallback.
    user_client_id = payload.client_id.strip() if payload.client_id else _new_user_client_id()
    bare_user_text = payload.message.strip()
    if rt.session_manager:
        try:
            session = _resolve_session(rt, payload.session_id)
            rt.session_manager.add_message(
                session.id, "user", bare_user_text,
                metadata=_user_message_metadata(user_client_id, payload.display_text),
            )
            if hasattr(rt.session_manager, "get_history"):
                history = rt.session_manager.get_history(session.id, limit=20)
            else:
                history = rt.session_manager.get_messages(session.id, limit=20)
            session_context = _build_session_context(history)
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Session context retrieval failed: %s", exc)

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
                bare_user_text,
                channel=payload.channel,
                session_context=session_context,
                session_id=session.id if session else None,
                include_debug=False,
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
                short = _public_stream_event_name(etype)
                public_payload = _public_stream_event_payload(etype, ev_payload)
                yield (
                    f"event: {short}\n"
                    f"data: {json.dumps(public_payload, ensure_ascii=False)}\n\n"
                ).encode("utf-8")
        finally:
            # Always let the task wind down so exceptions are drained.  Result
            # handling happens after ``finally`` so we do not hide errors with a
            # return from cleanup code.
            if not task.done():
                await task

        try:
            result = None if task.cancelled() else task.result()
        except Exception as exc:  # noqa: BLE001
            _record_stream_error_event(
                rt,
                exc=exc,
                user_text=bare_user_text,
                session_id=session.id if session else "",
            )
            yield (
                "event: error\n"
                f"data: {json.dumps(_stream_exception_payload(), ensure_ascii=False)}\n\n"
            ).encode("utf-8")
            return

        if result is None:
            return
        _record_task_failure_event(
            rt,
            result=result,
            user_text=bare_user_text,
            session_id=session.id if session else "",
        )

        # Persist + emit the final done frame (same shape as POST).
        if rt.session_manager:
            try:
                s = session or _resolve_session(rt, payload.session_id)
                rt.session_manager.add_message(
                    s.id, "assistant", result.get("text", ""),
                    metadata=_assistant_message_metadata(result),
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

        done_payload = public_turn_result(result, default_text=EMPTY_ASSISTANT_REPLY)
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
