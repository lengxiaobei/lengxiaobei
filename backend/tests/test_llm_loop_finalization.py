from __future__ import annotations

from backend.core.agent_types import Phase, RunState
from backend.core.llm_loop_finalization import EMPTY_LOOP_REPLY, finalize_llm_loop


class _Trace:
    def __init__(self) -> None:
        self.finished = []
        self.reflections = []

    def trace_finish_run(self, *args, **kwargs):
        self.finished.append((args, kwargs))

    def trace_add_reflection(self, *args, **kwargs):
        self.reflections.append((args, kwargs))


def test_finalize_llm_loop_uses_existing_reply_and_finishes_trace():
    state = RunState(
        phase=Phase.VERIFY,
        round_num=2,
        final_reply="  已完成  ",
        run_id="run-1",
        all_tool_calls=[{"name": "shell_exec"}],
    )
    trace = _Trace()
    events = []

    result = finalize_llm_loop(
        state=state,
        llm_response="ignored",
        started=0.0,
        trace=trace,
        strip_tool_tags=lambda text: text,
        fallback_reply_from_tool_observations=lambda _obs: "fallback",
        format_llm_failure_reply=lambda _reason, _message: "llm failed",
        llm_call_failed=False,
        llm_failure_reply="",
        emit_event=lambda name, payload: events.append((name, payload)),
    )

    assert result[0] == "已完成"
    assert result[1] == [{"name": "shell_exec"}]
    assert result[2] == 2
    assert result[3] == "run-1"
    assert events == [("turn.text", {"text": "已完成", "iterations": 2})]
    assert trace.finished[0][0][0] == "run-1"
    assert trace.finished[0][1]["status"] == "completed"


def test_finalize_llm_loop_falls_back_to_actionable_empty_reply():
    state = RunState(round_num=1)
    events = []

    result = finalize_llm_loop(
        state=state,
        llm_response="",
        started=0.0,
        trace=None,
        strip_tool_tags=lambda text: text,
        fallback_reply_from_tool_observations=lambda _obs: "",
        format_llm_failure_reply=lambda _reason, _message: "llm failed",
        llm_call_failed=False,
        llm_failure_reply="",
        emit_event=lambda name, payload: events.append((name, payload)),
    )

    assert result[0] == EMPTY_LOOP_REPLY
    assert "不能算完成" in result[0]
    assert "模型空返回" in result[0]
    assert "不在你的描述" in result[0]
    assert "请把需求说得更具体" not in result[0]
    assert "读/写文件" not in result[0]
    assert events == [("turn.text", {"text": EMPTY_LOOP_REPLY, "iterations": 1})]


def test_finalize_llm_loop_records_failure_reflection_for_trace():
    state = RunState(
        round_num=3,
        failure_count=1,
        final_reply="完成但有失败",
        run_id="run-failed",
        all_tool_calls=[{"name": "shell_exec"}, {"name": "web_search"}],
    )
    trace = _Trace()

    finalize_llm_loop(
        state=state,
        llm_response="",
        started=0.0,
        trace=trace,
        strip_tool_tags=lambda text: text,
        fallback_reply_from_tool_observations=lambda _obs: "",
        format_llm_failure_reply=lambda _reason, _message: "llm failed",
        llm_call_failed=False,
        llm_failure_reply="",
        emit_event=lambda _name, _payload: None,
    )

    assert trace.finished[0][1]["status"] == "completed_with_errors"
    assert trace.reflections[0][1]["trigger"] == "tool_failure"
    assert "2 次工具调用" in trace.reflections[0][1]["lesson"]
