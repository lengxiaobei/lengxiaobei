"""Finalization policy for Commander's multi-turn LLM loop."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from backend.core.agent_types import RunState
from backend.core.stream_events import emit_stream_event


EMPTY_LOOP_REPLY = (
    "这轮没有形成可用回复，也没有任何工具结果；不能算完成。"
    "卡点在模型空返回，不在你的描述。"
)


def finalize_llm_loop(
    *,
    state: RunState,
    llm_response: str,
    started: float,
    trace: Any,
    strip_tool_tags: Callable[[str], str],
    fallback_reply_from_tool_observations: Callable[..., str],
    format_llm_failure_reply: Callable[[str, str], str],
    llm_call_failed: bool,
    llm_failure_reply: str,
    emit_event: Callable[[str, dict[str, Any]], None] = emit_stream_event,
) -> tuple[str, list[dict[str, Any]], int, str, list[dict[str, Any]]]:
    """Settle the final reply, stream it, finish trace, and return loop result."""
    if not state.final_reply:
        state.final_reply = strip_tool_tags(llm_response) if llm_response else ""
    if not state.final_reply:
        state.final_reply = fallback_reply_from_tool_observations(state.tool_observations)
    if not state.final_reply:
        if llm_call_failed:
            state.final_reply = llm_failure_reply or format_llm_failure_reply("unknown", "")
        else:
            state.final_reply = EMPTY_LOOP_REPLY
    state.final_reply = state.final_reply.strip()

    emit_event("turn.text", {
        "text": state.final_reply,
        "iterations": state.round_num,
    })

    _finish_trace(
        state=state,
        trace=trace,
        started=started,
    )

    return (
        state.final_reply,
        state.all_tool_calls,
        state.round_num,
        state.run_id,
        state.tool_observations,
    )


def _finish_trace(*, state: RunState, trace: Any, started: float) -> None:
    if not trace or not state.run_id:
        return

    elapsed_ms = (time.time() - started) * 1000
    status = "completed" if not state.failure_count else "completed_with_errors"
    trace.trace_finish_run(
        state.run_id,
        status=status,
        final_reply=state.final_reply[:500],
        total_tool_calls=len(state.all_tool_calls),
        total_steps=state.round_num,
        elapsed_ms=elapsed_ms,
    )
    if state.failure_count > 0:
        trace.trace_add_reflection(
            state.run_id,
            diagnosis=f"任务完成但有 {state.failure_count} 个工具调用失败",
            kind="auto",
            trigger="tool_failure",
            lesson=f"共 {len(state.all_tool_calls)} 次工具调用，{state.failure_count} 次失败",
        )
