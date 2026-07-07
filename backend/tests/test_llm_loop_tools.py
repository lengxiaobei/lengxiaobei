from __future__ import annotations

import asyncio

from backend.core.agent_types import RunState
from backend.core.llm_loop_tools import execute_tool_calls


class _Guardrail:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, bool]] = []
        self.halt_decision = None

    def after_call(self, name, args, _result, *, failed: bool) -> None:
        self.calls.append((name, args, failed))


class _Trace:
    def __init__(self) -> None:
        self.tool_calls: list[dict] = []
        self.failure_patterns: list[dict] = []

    def trace_add_tool_call(self, run_id, tool, args, result, **kwargs) -> None:
        self.tool_calls.append({
            "run_id": run_id,
            "tool": tool,
            "args": args,
            "result": result,
            **kwargs,
        })

    def record_failure_pattern(self, **kwargs) -> None:
        self.failure_patterns.append(kwargs)


def test_execute_tool_calls_parallelizes_read_batches_and_serializes_writes():
    state = RunState(run_id="run-1")
    guardrail = _Guardrail()
    events: list[str] = []

    async def execute_tool(name: str, _args: dict):
        events.append(f"start:{name}")
        if name.startswith("read"):
            await asyncio.sleep(0.01)
        events.append(f"end:{name}")
        return {"ok": True, "name": name}

    result = asyncio.run(execute_tool_calls(
        tool_calls=[
            {"name": "read_a", "args": {}},
            {"name": "read_b", "args": {}},
            {"name": "shell_exec", "args": {"command": "echo ok"}},
            {"name": "read_c", "args": {}},
        ],
        state=state,
        step_id="step-1",
        execute_tool=execute_tool,
        trace=None,
        tool_guardrail=guardrail,
    ))

    assert events.index("start:read_b") < events.index("end:read_a")
    assert events.index("start:shell_exec") > events.index("end:read_a")
    assert events.index("start:shell_exec") > events.index("end:read_b")
    assert events.index("start:read_c") > events.index("end:shell_exec")
    assert result.has_failures is False
    assert len(state.all_tool_calls) == 4
    assert len(state.tool_observations) == 4
    assert len(guardrail.calls) == 4
    assert '<tool_result name="shell_exec">' in result.tool_results_text


def test_execute_tool_calls_records_failures_trace_and_guardrails():
    state = RunState(run_id="run-2")
    guardrail = _Guardrail()
    trace = _Trace()

    async def execute_tool(name: str, _args: dict):
        if name == "bad_tool":
            return {"error": "boom"}
        return {"ok": True}

    result = asyncio.run(execute_tool_calls(
        tool_calls=[
            {"name": "bad_tool", "args": {"x": 1}},
            {"name": "good_tool", "args": {}},
        ],
        state=state,
        step_id="step-2",
        execute_tool=execute_tool,
        trace=trace,
        tool_guardrail=guardrail,
    ))

    assert result.has_failures is True
    assert state.failure_count == 1
    assert state.tool_observations[0]["result"] == {"error": "boom"}
    assert guardrail.calls == [
        ("bad_tool", {"x": 1}, True),
        ("good_tool", {}, False),
    ]
    assert trace.tool_calls[0]["ok"] is False
    assert trace.tool_calls[0]["error"] == "boom"
    assert trace.failure_patterns[0]["tool"] == "bad_tool"
