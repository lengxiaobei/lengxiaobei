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
from backend.autonomy.failure_event import FailureEventJournal
from backend.core.stream_events import set_event_sink, reset_event_sink
from backend.core.turn_result import EMPTY_ASSISTANT_REPLY, public_turn_result

logger = logging.getLogger(__name__)

router = APIRouter()


# Cap how much of the quoted message we inline — a 10 KB assistant
# reply should not blow up the new prompt.  The LLM only needs the
# gist to anchor its answer; full context still lives in session.
_REFERENCE_QUOTE_MAX_CHARS = 800
_FAILURE_USER_GOAL_MAX_CHARS = 120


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
        else:
            session = rt.session_manager.get_or_create(sid)
        if hasattr(rt.session_manager, "set_active"):
            try:
                rt.session_manager.set_active(session.id)
            except Exception:
                logger.debug("Failed to mark explicit session active", exc_info=True)
        return session
    return rt.session_manager.get_or_create()


def _new_user_client_id() -> str:
    """Stable id we attach to a user message so it can be referenced later."""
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


def _assistant_message_metadata(result: dict[str, Any], parent_user_id: str) -> dict[str, Any]:
    """Persist structured turn data so refreshed chat history keeps evidence."""
    public = public_turn_result(result, default_text=EMPTY_ASSISTANT_REPLY)
    return {
        "client_id": _new_assistant_client_id(),
        "parent_user_id": parent_user_id,
        "plan": public.get("plan"),
        "task_contract": public.get("task_contract"),
        "task_assessment": public.get("task_assessment"),
        "task_run": public.get("task_run"),
        "tool_calls": public.get("tool_calls"),
        "iterations": public.get("iterations"),
        "elapsed_ms": public.get("elapsed_ms"),
        "run_id": public.get("run_id"),
    }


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


def _auto_failure_source(result: dict[str, Any]) -> str:
    task_run = _turn_mapping(result.get("task_run"))
    assessment = _turn_mapping(result.get("task_assessment"))
    run_status = str(task_run.get("status") or "")
    assessment_status = str(assessment.get("status") or "")
    status = run_status or assessment_status
    failure = _turn_mapping(task_run.get("failure"))
    evidence = _turn_mapping(assessment.get("evidence")) or _turn_mapping(task_run.get("evidence"))
    reason = " ".join(
        str(part or "")
        for part in (
            failure.get("summary"),
            assessment.get("reason"),
            _turn_mapping(task_run.get("verification")).get("summary"),
        )
    ).lower()

    if status not in {"blocked", "failed", "completed_unverified", "stalled", "incomplete"}:
        return ""
    if assessment_status == "stalled" or "no tool" in reason or "no tool was executed" in reason:
        return "no_tool_call"
    if _turn_list(evidence.get("failures")) or ("tool" in reason and "fail" in reason):
        return "tool_error"
    return "didnt_act"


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
    assessment = _turn_mapping(result.get("task_assessment"))
    failure = _turn_mapping(task_run.get("failure"))
    verification = _turn_mapping(task_run.get("verification"))
    status = str(task_run.get("status") or assessment.get("status") or source)
    reason = str(
        failure.get("summary")
        or assessment.get("reason")
        or verification.get("summary")
        or "task did not complete with verifiable evidence"
    )
    objective = str(task_run.get("objective") or user_text).strip()
    message_id = str(task_run.get("id") or result.get("run_id") or "")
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
        discovery_report = _discover_failure_event_tasks(rt)
        try:
            rt.emit(
                "failure_event.recorded",
                {
                    "id": event.id,
                    "source": event.source,
                    "session_id": event.session_id,
                    "message_id": event.message_id,
                    "suspected_area": event.suspected_area,
                    "severity": event.severity,
                    "auto": True,
                    "discovered_tasks": discovery_report.get("inserted", 0),
                },
            )
        except Exception:
            logger.debug("Runtime did not accept automatic failure_event.recorded", exc_info=True)
    except Exception:
        logger.exception("Automatic FailureEvent persistence failed")


def _discover_failure_event_tasks(rt: Any) -> dict[str, Any]:
    """Promote fresh FailureEvents into pending repair tasks when possible."""
    runner = getattr(rt, "task_runner", None)
    discovery = getattr(runner, "discovery", None)
    if discovery is None:
        return {"ok": False, "inserted": 0, "reason": "runner_unavailable"}
    try:
        report = discovery.run(source_types={"failure_event"})
        return {
            "ok": True,
            "discovered": report.discovered,
            "inserted": report.inserted,
            "by_source": report.by_source,
            "skipped": report.skipped,
        }
    except Exception:
        logger.exception("FailureEvent task discovery failed")
        return {"ok": False, "inserted": 0, "reason": "discovery_failed"}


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
        plan = meta.get("plan") if isinstance(meta.get("plan"), dict) else {}
        intent = str(plan.get("intent") or "")
        args = plan.get("args") if isinstance(plan.get("args"), dict) else {}
        if task_run_context:
            if args.get("title"):
                task_run_context["title"] = str(args.get("title") or "").strip()
            if args.get("kind"):
                task_run_context["kind"] = str(args.get("kind") or "generic").strip()
            task_run_context["open_after_create"] = bool(args.get("open_after_create"))
            return task_run_context
        if intent not in {"local_html_artifact", "local_markdown_artifact", "install_recent_artifact"}:
            continue
        path = str(args.get("path") or "").strip()
        if not path:
            path = _artifact_path_from_tool_calls(meta.get("tool_calls"))
        if not path or not path.lower().endswith((".html", ".htm", ".md", ".markdown")):
            continue
        title = str(args.get("title") or "").strip()
        if not title:
            parts = path.replace("\\", "/").split("/")
            title = parts[-2] if len(parts) >= 2 else "冷小北小工具"
        launcher_path = str(args.get("launcher_path") or "").strip()
        if not launcher_path:
            launcher_path = _launcher_path_from_tool_calls(meta.get("tool_calls"))
        return {
            "intent": intent if intent != "install_recent_artifact" else "local_html_artifact",
            "title": title,
            "kind": str(args.get("kind") or "generic"),
            "path": path,
            "launcher_path": launcher_path,
            "open_after_create": bool(args.get("open_after_create")),
        }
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


def _artifact_path_from_tool_calls(tool_calls: Any) -> str:
    if not isinstance(tool_calls, list):
        return ""
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        name = str(call.get("name") or "")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        if name == "filesystem_write":
            path = str(args.get("path") or "").strip()
            if path:
                return path
    return ""


def _launcher_path_from_tool_calls(tool_calls: Any) -> str:
    if not isinstance(tool_calls, list):
        return ""
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        name = str(call.get("name") or "")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        if name != "filesystem_write":
            continue
        path = str(args.get("path") or "").strip()
        if _is_launcher_path(path):
            return path
    return ""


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
            session = _resolve_session(rt, payload.session_id)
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
            if hasattr(rt.session_manager, "get_history"):
                history = rt.session_manager.get_history(session.id, limit=20)
            else:
                history = rt.session_manager.get_messages(session.id, limit=20)
            session_context = _build_session_context(history)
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
    _record_task_failure_event(
        rt,
        result=result,
        user_text=bare_user_text,
        session_id=session.id if session else "",
    )

    # Store assistant response in session
    if rt.session_manager:
        try:
            session = session or _resolve_session(rt, payload.session_id)
            response_text = result.get("text", "")
            rt.session_manager.add_message(
                session.id, "assistant", response_text,
                metadata=_assistant_message_metadata(result, user_client_id),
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
    discovery_report = _discover_failure_event_tasks(rt)
    try:
        rt.emit(
            "failure_event.recorded",
            {
                "id": event.id,
                "source": event.source,
                "session_id": event.session_id,
                "message_id": event.message_id,
                "suspected_area": event.suspected_area,
                "severity": event.severity,
                "auto": False,
                "discovered_tasks": discovery_report.get("inserted", 0),
            },
        )
    except Exception:
        logger.debug("Runtime did not accept failure_event.recorded", exc_info=True)
    return {"ok": True, "event": event.to_dict()}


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
            session = _resolve_session(rt, payload.session_id)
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
            if hasattr(rt.session_manager, "get_history"):
                history = rt.session_manager.get_history(session.id, limit=20)
            else:
                history = rt.session_manager.get_messages(session.id, limit=20)
            session_context = _build_session_context(history)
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
            # Always let the task wind down so exceptions are drained.  Result
            # handling happens after ``finally`` so we do not hide errors with a
            # return from cleanup code.
            if not task.done():
                await task

        try:
            result = None if task.cancelled() else task.result()
        except Exception as exc:  # noqa: BLE001
            yield (
                "event: error\n"
                f"data: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"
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
                    metadata=_assistant_message_metadata(result, user_client_id),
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
