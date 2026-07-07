"""Text-only reply policy for Commander's multi-turn loop."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from backend.core.agent_types import RunState
from backend.core.task_contract import TaskContract, format_task_contract_for_prompt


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
            "这轮没有真正动手：这个请求需要实际执行，但模型连续只给了口头答复。\n\n"
            "下一步：把目标拆成一个最小动作重新执行，或直接换成能落地的工具路径。"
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
        state.final_reply = _unfulfilled_intent_final_reply()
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
        "⚠️ 本轮任务契约要求真实工具执行，但你刚才没有调用任何工具。\n"
        f"{format_task_contract_for_prompt(task_contract)}\n\n"
        "请二选一：\n"
        "1. 立即调用一个能推进任务的工具；\n"
        "2. 如果确实不能执行，给出明确阻塞原因。"
    )


def _unfulfilled_intent_warning() -> str:
    return (
        "⚠️ 你刚才的回复里有「让我X一下/我来X」之类的承诺,"
        "但**同一个回复里没有调用任何工具**。\n"
        "**本轮必须二选一,缺一不可:**\n"
        "(a) 调一个工具去真的做这件事。推荐:\n"
        "    - `filesystem_read` 看项目里的文档\n"
        "    - `code_search` 在代码里找\n"
        "    - `web_search` 联网查\n"
        "    - `shell_readonly` 跑命令\n"
        "(b) 不用工具,直接给最终答案。\n\n"
        "如果不知道该调哪个,先 `filesystem_read` "
        "`docs/` 下的架构、计划或复盘文档。"
    )


def _unfulfilled_intent_final_reply() -> str:
    return (
        "我刚才只是在说要做，但没有实际调用工具；这不能算完成。\n\n"
        "这次先停在这里，不假装已经处理。请把要查、要读、要改的目标说成一个明确动作，"
        "我会直接执行。"
    )


def _deferred_tool_offer_warning() -> str:
    return (
        "⚠️ 你刚才把可执行的下一步又交还给用户确认了。"
        "本轮任务还没完成；如果你已经知道下一步该用哪个工具，"
        "并且该工具在可用工具列表里，就直接调用它继续做。"
        "只有工具确实不可用、权限不足或信息不足时，才能收尾说明阻塞原因。"
    )
