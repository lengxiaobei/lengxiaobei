"""Tool-call gates for text-only turns inside the LLM loop."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from backend.core.agent_types import RunState
from backend.core.task_contract import TaskContract


GateAction = Literal["continue", "break", "pass"]


@dataclass(frozen=True)
class TextGateDecision:
    """How the main loop should proceed after a text-only gate check."""

    action: GateAction


def handle_text_only_tool_calls(
    *,
    text: str,
    llm_response: str,
    tool_calls: list[dict],
    state: RunState,
    task_contract: TaskContract | None,
    strip_tool_tags: Callable[[str], str],
    looks_like_unfulfilled_intent: Callable[[str], bool],
    looks_like_deferred_tool_offer: Callable[[str], bool],
    should_keep_turn_text_only: Callable[[TaskContract | None], bool],
) -> TextGateDecision:
    """Keep plain chat/analysis turns out of the tool loop."""
    if not tool_calls or not should_keep_turn_text_only(task_contract):
        return TextGateDecision(action="pass")

    text_only = strip_tool_tags(llm_response).strip()
    if (
        not getattr(state, "_plain_turn_tool_warned", False)
        and (
            not text_only
            or looks_like_unfulfilled_intent(text_only)
            or looks_like_deferred_tool_offer(text_only)
        )
    ):
        state._plain_turn_tool_warned = True
        if text_only:
            state.conversation.append({"role": "assistant", "content": text_only})
        state.conversation.append({
            "role": "user",
            "content": (
                "这轮是普通聊天/回复评价，不需要工具。"
                f"请直接回答用户原话：{text[:500]}"
            ),
        })
        return TextGateDecision(action="continue")

    state.final_reply = text_only or "这句不用查工具，我直接回应：你说得对，刚才回复偏了。"
    return TextGateDecision(action="break")


def handle_forced_text_only_skill(
    *,
    text: str,
    llm_response: str,
    tool_calls: list[dict],
    state: RunState,
    task_contract: TaskContract | None,
    matched_skills: list,
    strip_tool_tags: Callable[[str], str],
    should_force_text_only: Callable[[list, str, TaskContract | None], bool],
) -> TextGateDecision:
    """Prevent the fallback skill from turning vague chat into tool work."""
    if not (
        state.round_num == 1
        and tool_calls
        and should_force_text_only(matched_skills, text, task_contract)
    ):
        return TextGateDecision(action="pass")

    text_only = strip_tool_tags(llm_response).strip()
    if text_only:
        state.final_reply = text_only
    else:
        state.final_reply = (
            "我目前没有针对此任务的专用 skill，所以这次回答"
            "先用文字形式说明——你可以把需求说得更具体一些，"
            "或者直接告诉我你想做什么。"
        )
    return TextGateDecision(action="break")
