"""Text-only reply policy for Commander's multi-turn loop."""

from __future__ import annotations

from dataclasses import dataclass
import re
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
        deferred_offer = bool(
            task_contract
            and task_contract.requires_tools
            and looks_like_deferred_tool_offer(stripped_reply)
        )
        if (
            deferred_offer
            and state.round_num < max_tool_rounds
        ):
            state.conversation.append({"role": "assistant", "content": llm_response})
            state._deferred_tool_offer_warned = True
            state._deferred_tool_offer_warning_count = (
                getattr(state, "_deferred_tool_offer_warning_count", 0) + 1
            )
            state.conversation.append({"role": "user", "content": _deferred_tool_offer_warning()})
            return TextReplyDecision(action="continue", stripped_reply=stripped_reply)
        if deferred_offer:
            state.final_reply = _deferred_tool_offer_final_reply(stripped_reply)
            return TextReplyDecision(action="break", stripped_reply=stripped_reply)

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
        return "这句不用查工具；我应该直接接住你的话，而不是把它变成任务确认。"
    return (
        "我刚才只是在说要做，但没有实际执行；这不能算处理完。\n\n"
        "这次先停在这里，不假装已经处理。请把要查、要读、要改的目标说成一个明确动作。"
    )


def _deferred_tool_offer_warning() -> str:
    return (
        "⚠️ 你刚才把能直接做的下一步又交还给用户确认了。"
        "如果信息已经足够，直接给最终结论；如果已经知道下一步该怎么推进，就直接调用可用工具继续做；"
        "只有工具不可用、权限不足或信息不够时，才能收尾说明阻塞原因。"
        "不要再问用户是否继续、要不要你先做、或想往哪边走。"
    )


def _deferred_tool_offer_final_reply(reply: str) -> str:
    chunks = [chunk.strip() for chunk in re.split(r"\n{2,}", reply or "") if chunk.strip()]
    if chunks and _looks_like_permission_handoff(chunks[-1]):
        chunks = chunks[:-1]
    text = "\n\n".join(chunks).strip()
    return text or (
        "这轮已经拿到工具结果，但最终回复又把动作确认交回给用户。"
        "我先停在当前结论，不把它伪装成完成。"
    )


def _looks_like_permission_handoff(text: str) -> bool:
    compact = re.sub(r"\s+", "", text or "")
    if not compact:
        return False
    if not any(marker in compact for marker in (
        "要不要我", "要我先", "要我现在", "要先做", "需要我继续", "需要我下次",
        "是否需要我", "我可以继续", "我可以接着", "你想往哪边走",
    )) and not re.search(r"要我.{0,10}(跑|查|读|改|找|拆|列|整理|继续|动|执行|验证)", compact):
        return False
    return "?" in compact or "？" in compact or "吗" in compact or "还是" in compact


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
