"""Text-only reply policy for Commander's multi-turn loop."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from backend.core.agent_types import RunState
from backend.core.task_contract import TaskContract


LoopAction = Literal["continue", "break"]


@dataclass(frozen=True)
class TextReplyDecision:
    """How the main loop should proceed after a no-tool LLM response."""

    action: LoopAction
    stripped_reply: str


def handle_text_only_reply(
    *,
    llm_response: str,
    state: RunState,
    task_contract: TaskContract | None,
    max_tool_rounds: int,
    strip_tool_tags: Callable[[str], str],
    looks_like_unfulfilled_intent: Callable[[str], bool],
    looks_like_deferred_tool_offer: Callable[[str], bool],
) -> TextReplyDecision:
    """Apply structural guards for text replies that contain no tool calls."""
    stripped_reply = strip_tool_tags(llm_response)

    if task_contract and task_contract.requires_tools and not state.tool_observations:
        if (
            not getattr(state, "_task_contract_warned", False)
            and state.round_num < max_tool_rounds
        ):
            state.conversation.append({"role": "assistant", "content": llm_response})
            state._task_contract_warned = True
            state.conversation.append({
                "role": "user",
                "content": _task_contract_warning(task_contract),
            })
            return TextReplyDecision(action="continue", stripped_reply=stripped_reply)
        state.final_reply = (
            "我刚才没有真正执行这个动作，继续说空话没有意义。\n\n"
            "先停一下：请把目标收成一个最小动作，或者直接给我能落地的路径，"
            "我下一步会按这个动作执行。"
        )
        return TextReplyDecision(action="break", stripped_reply=stripped_reply)

    if not state.tool_observations and looks_like_unfulfilled_intent(stripped_reply):
        if (
            state.round_num < max_tool_rounds
            and not getattr(state, "_unfulfilled_intent_warned", False)
        ):
            state.conversation.append({"role": "assistant", "content": llm_response})
            state._unfulfilled_intent_warned = True
            state.conversation.append({"role": "user", "content": _unfulfilled_intent_warning()})
            return TextReplyDecision(action="continue", stripped_reply=stripped_reply)
        state.final_reply = _unfulfilled_intent_final_reply(task_contract)
        return TextReplyDecision(action="break", stripped_reply=stripped_reply)

    if state.tool_observations:
        if (
            task_contract
            and task_contract.requires_tools
            and looks_like_deferred_tool_offer(stripped_reply)
            and state.round_num < max_tool_rounds
            and not getattr(state, "_deferred_tool_offer_warned", False)
        ):
            state.conversation.append({"role": "assistant", "content": llm_response})
            state._deferred_tool_offer_warned = True
            state.conversation.append({"role": "user", "content": _deferred_tool_offer_warning()})
            return TextReplyDecision(action="continue", stripped_reply=stripped_reply)

        state.final_reply = stripped_reply
        return TextReplyDecision(action="break", stripped_reply=stripped_reply)

    return TextReplyDecision(action="break", stripped_reply=stripped_reply)


def _task_contract_warning(task_contract: TaskContract) -> str:
    return (
        "⚠️ 用户要的是实际处理，不是口头说明。你刚才没有调用任何工具。\n"
        f"{_format_action_hint(task_contract)}\n\n"
        "现在直接做一个选择：调用最能推进结果的工具；如果确实做不了，"
        "用一句话说明真实阻塞点。"
    )


def _unfulfilled_intent_warning() -> str:
    return (
        "⚠️ 你刚才说了要去做，但没有真的调用工具。\n"
        "现在要么马上调用一个能推进的工具，要么直接给最终答案；"
        "不要再用“我来查/稍等/我现在重新处理”收尾。"
    )


def _unfulfilled_intent_final_reply(task_contract: TaskContract | None = None) -> str:
    if task_contract and not task_contract.requires_tools and task_contract.kind in {"chat", "analysis"}:
        if "reply_review" in task_contract.capabilities:
            return (
                "问题在这：我没有直接评价上一轮回复，"
                "而是又把你的反馈拐成了“要查/要做”的动作。"
            )
        return "这句不用查工具；我应该直接接住你的话，而不是把它变成任务确认。"
    return (
        "我刚才只是在说要做，但没有实际执行；这不能算处理完。\n\n"
        "这次先停在这里，不假装已经处理。请把要查、要读、要改的目标说成一个明确动作。"
    )


def _deferred_tool_offer_warning() -> str:
    return (
        "⚠️ 你刚才把能直接做的下一步又交还给用户确认了。"
        "如果已经知道下一步该怎么推进，就直接调用可用工具继续做；"
        "只有工具不可用、权限不足或信息不够时，才能收尾说明阻塞原因。"
    )


def _format_action_hint(task_contract: TaskContract) -> str:
    lines = [
        f"目标：{task_contract.objective}",
        f"类型：{task_contract.kind}",
    ]
    if task_contract.preferred_tools:
        lines.append(f"优先工具：{', '.join(task_contract.preferred_tools)}")
    if task_contract.acceptance_checks:
        lines.append("完成标准：")
        lines.extend(f"- {item}" for item in task_contract.acceptance_checks)
    return "\n".join(lines)
