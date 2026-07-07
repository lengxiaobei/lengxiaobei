"""Tool-execution stage for Commander's multi-turn loop."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from backend.core.agent_types import RunState, TOOL_RESULT_TEMPLATE
from backend.core.stream_events import emit_stream_event


MUTATING_TOOLS = {
    "shell_exec",
    "filesystem_write",
    "filesystem_edit",
    "filesystem_delete",
    "filesystem_append",
}


@dataclass
class ToolBatchResult:
    """Result of executing one model-requested batch of tool calls."""

    tool_results_text: str = ""
    has_failures: bool = False


async def execute_tool_calls(
    *,
    tool_calls: list[dict[str, Any]],
    state: RunState,
    step_id: str,
    execute_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
    trace: Any,
    tool_guardrail: Any,
) -> ToolBatchResult:
    """Execute a tool batch, preserving sequential writes and parallel reads."""
    batch_result = ToolBatchResult()

    async def _exec_one(tc: dict[str, Any]) -> tuple[dict[str, Any], Any, bool, float]:
        started = time.time()
        result = await execute_tool(tc["name"], tc["args"])
        elapsed = (time.time() - started) * 1000
        ok = not (isinstance(result, dict) and result.get("error"))
        return tc, result, ok, elapsed

    groups: list[list[dict[str, Any]]] = []
    current_group: list[dict[str, Any]] = []
    for tc in tool_calls:
        if tc["name"] in MUTATING_TOOLS:
            if current_group:
                groups.append(current_group)
                current_group = []
            groups.append([tc])
        else:
            current_group.append(tc)
    if current_group:
        groups.append(current_group)

    for group in groups:
        if len(group) == 1:
            results = [await _exec_one(group[0])]
        else:
            results = await asyncio.gather(*[_exec_one(tc) for tc in group])

        for tc, result, ok, tool_elapsed in results:
            state.all_tool_calls.append(tc)
            _emit_tool_result(tc, result, ok, tool_elapsed)

            if not ok:
                batch_result.has_failures = True
                state.record_failure()

            _record_trace(
                trace=trace,
                run_id=state.run_id,
                tc=tc,
                result=result,
                ok=ok,
                step_id=step_id,
                tool_elapsed=tool_elapsed,
            )

            state.tool_observations.append({
                "tool": tc["name"],
                "args": tc["args"],
                "result": result,
            })
            state.record_tool_call(tc["name"], tc["args"], ok)
            tool_guardrail.after_call(tc["name"], tc["args"], result, failed=not ok)

            result_text = json.dumps(result, ensure_ascii=False, default=str)
            if len(result_text) > 4000:
                result_text = result_text[:4000] + "\n... (truncated)"
            batch_result.tool_results_text += (
                TOOL_RESULT_TEMPLATE.format(name=tc["name"], result=result_text)
                + "\n"
            )

    return batch_result


def _emit_tool_result(
    tc: dict[str, Any],
    result: Any,
    ok: bool,
    tool_elapsed: float,
) -> None:
    result_preview = ""
    if isinstance(result, dict):
        if result.get("error"):
            result_preview = f"error: {str(result['error'])[:160]}"
        else:
            result_preview = str(result)[:200]
    else:
        result_preview = str(result)[:200]
    emit_stream_event("turn.tool", {
        "name": tc.get("name", "?"),
        "args_preview": str(tc.get("args") or {})[:160],
        "ok": ok,
        "elapsed_ms": round(tool_elapsed, 1),
        "result_preview": result_preview,
    })


def _record_trace(
    *,
    trace: Any,
    run_id: str | None,
    tc: dict[str, Any],
    result: Any,
    ok: bool,
    step_id: str,
    tool_elapsed: float,
) -> None:
    if not trace or not run_id:
        return
    error_msg = str(result.get("error", "")) if (not ok and isinstance(result, dict)) else ""
    trace.trace_add_tool_call(
        run_id,
        tc["name"],
        tc["args"],
        result,
        step_id=step_id,
        ok=ok,
        error=error_msg,
        elapsed_ms=tool_elapsed,
    )
    if not ok and error_msg:
        try:
            trace.record_failure_pattern(
                pattern=f"tool:{tc['name']}:{error_msg[:100]}",
                tool=tc["name"],
                error_signature=error_msg[:200],
            )
        except Exception:
            pass
