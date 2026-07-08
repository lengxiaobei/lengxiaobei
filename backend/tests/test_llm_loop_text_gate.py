from __future__ import annotations

from backend.core.agent_types import RunState
from backend.core.llm_loop_text_gate import (
    handle_forced_text_only_skill,
    handle_text_only_tool_calls,
)


def test_text_only_tool_gate_reprompts_plain_turn_once():
    state = RunState(round_num=1)

    decision = handle_text_only_tool_calls(
        text="我很无语",
        llm_response="我来查一下<tool name=\"web_search\">{}</tool>",
        tool_calls=[{"name": "web_search", "args": {}}],
        state=state,
        task_contract=None,
        strip_tool_tags=lambda text: text.split("<tool", 1)[0].strip(),
        looks_like_unfulfilled_intent=lambda text: "查" in text,
        looks_like_deferred_tool_offer=lambda _text: False,
        should_keep_turn_text_only=lambda _contract: True,
    )

    assert decision.action == "continue"
    assert state._plain_turn_tool_warned is True
    assert state.conversation[-1]["role"] == "user"
    assert "普通聊天/回复评价" in state.conversation[-1]["content"]
    assert "我很无语" in state.conversation[-1]["content"]


def test_text_only_tool_gate_breaks_with_stripped_reply_after_warning():
    state = RunState(round_num=2)
    state._plain_turn_tool_warned = True

    decision = handle_text_only_tool_calls(
        text="我很无语",
        llm_response="你说得对，刚才回复偏了。<tool name=\"web_search\">{}</tool>",
        tool_calls=[{"name": "web_search", "args": {}}],
        state=state,
        task_contract=None,
        strip_tool_tags=lambda text: text.split("<tool", 1)[0].strip(),
        looks_like_unfulfilled_intent=lambda _text: False,
        looks_like_deferred_tool_offer=lambda _text: False,
        should_keep_turn_text_only=lambda _contract: True,
    )

    assert decision.action == "break"
    assert state.final_reply == "你说得对，刚才回复偏了。"


def test_forced_text_only_skill_strips_tool_calls_on_first_round():
    state = RunState(round_num=1)

    decision = handle_forced_text_only_skill(
        text="今天怎么样",
        llm_response="先按当前状态判断。<tool name=\"shell_exec\">{}</tool>",
        tool_calls=[{"name": "shell_exec", "args": {}}],
        state=state,
        task_contract=None,
        matched_skills=[{"name": "general_task"}],
        strip_tool_tags=lambda text: text.split("<tool", 1)[0].strip(),
        should_force_text_only=lambda _skills, _text, _contract: True,
    )

    assert decision.action == "break"
    assert state.final_reply == "先按当前状态判断。"
