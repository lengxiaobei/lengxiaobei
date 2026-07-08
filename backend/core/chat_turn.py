"""Direct text turn composition for ordinary conversation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


CallLLM = Callable[[list[dict[str, str]], str], Awaitable[str]]
ParseToolCalls = Callable[[str], list[dict]]
StripToolTags = Callable[[str], str]


DIRECT_REPLY_TURN_GUIDE = (
    "【回应方式】只回应上面这句。按工作搭子口径：先接住错位或问题，"
    "再给判断，最后落到你的执行标准或最小闭环；产品/架构只收方向和取舍；"
    "并行会话只确认边界；情绪默认按本轮互动反馈理解。"
    "不要输出工具、来源包或任务状态；够了就停在你的标准上。"
)


@dataclass(frozen=True)
class ChatTurnResult:
    """Result from a direct conversational turn."""

    reply: str
    calls: int


async def compose_chat_turn(
    *,
    user_text: str,
    session_context: str,
    call_llm: CallLLM,
    parse_tool_calls: ParseToolCalls,
    strip_tool_tags: StripToolTags,
) -> ChatTurnResult:
    """Generate a plain conversational answer without entering the tool loop."""
    system = build_chat_turn_system_prompt(session_context)
    conversation = [{"role": "user", "content": _direct_user_message(user_text)}]
    response = await call_llm(conversation, system)
    calls = 1

    reply = strip_tool_tags(response).strip()
    if _needs_text_retry(response=response, parse_tool_calls=parse_tool_calls):
        conversation.extend([
            {"role": "assistant", "content": response},
            {
                "role": "user",
                "content": (
                    "按普通对话直接回应上一句话。不要输出工具标签、执行承诺、"
                    "来源包或任务状态。"
                ),
            },
        ])
        response = await call_llm(conversation, system)
        calls += 1
        reply = strip_tool_tags(response).strip()
    elif _needs_direct_reply_retry(reply):
        conversation.extend([
            {"role": "assistant", "content": response},
            {
                "role": "user",
                "content": (
                    "上一版没有形成回应，或尾句仍把动作放回对方。重写一次："
                    "给判断，说明你会按什么标准处理，然后结束；最后一句只写你的执行标准或本轮结论。"
                ),
            },
        ])
        response = await call_llm(conversation, system)
        calls += 1
        reply = strip_tool_tags(response).strip()

    return ChatTurnResult(reply=reply or EMPTY_ASSISTANT_REPLY, calls=calls)


def _direct_user_message(user_text: str) -> str:
    parts = [user_text.strip(), DIRECT_REPLY_TURN_GUIDE]
    scenario_guide = _scenario_turn_guide(user_text)
    if scenario_guide:
        parts.append(scenario_guide)
    return "\n\n".join(part for part in parts if part).strip()


def _scenario_turn_guide(user_text: str) -> str:
    text = (user_text or "").strip()
    if _looks_like_emotion_feedback(text):
        return (
            "【本句判断】这是一句完整的本轮互动反馈。直接承认你增加了负担，"
            "收在你的下一轮执行标准；不要要求用户提供定位信息、方向或下一步。"
        )
    return ""


def _looks_like_emotion_feedback(text: str) -> bool:
    compact = "".join((text or "").split())
    if len(compact) > 18:
        return False
    return any(marker in compact for marker in (
        "无语", "很烦", "烦死", "服了", "崩溃", "累了",
    ))


def build_chat_turn_system_prompt(session_context: str = "") -> str:
    """Build the dedicated system prompt for non-tool conversational turns."""
    parts = [
        "你是冷小北，一个本地优先的工作搭子。",
        "这是一轮普通对话或基于用户原话的就地分析；本轮不进工具流程，但不要否认你具备读写文件、运行命令、跑测试和操作浏览器的本地能力。",
        "回复工作流：先接住用户当前话里的错位、情绪或问题；再给清楚判断；最后收在你的执行标准、最小闭环或当前结论。",
        "不满/纠错：说明你哪里增加了负担，把下一步责任留在自己，不让用户提醒、监督、打断或重述需求。",
        "产品/架构：只给方向、取舍和最小落地形态；没有内容不设小标题，也不转成代码邀约。",
        "并行会话或协作边界：确认分工和冲突处理，责任留在你这边。",
        "情绪：这一句已经足够，按本轮互动反馈处理，说明你增加的负担和改法；不要求定位信息，不区分上一轮还是新事，不转生活安慰。",
        "状态和本地事实没有工具结果时不编；正文不展示来源包、执行记录、任务状态或内部规则。",
        "收尾句必须落在你的执行标准；不要追加开放邀请，不能以用户同意、继续输入、下一步许可或监督为条件。",
        "回答简洁，中文优先。",
    ]
    if session_context.strip():
        parts.append("\n最近对话上下文：\n" + session_context.strip()[:2000])
    return "\n".join(parts)


def _needs_text_retry(
    *,
    response: str,
    parse_tool_calls: ParseToolCalls,
) -> bool:
    return bool(parse_tool_calls(response))


def _needs_direct_reply_retry(reply: str) -> bool:
    compact = "".join((reply or "").split())
    if not compact:
        return False
    if len(compact) <= 24 and ("?" in compact or "？" in compact):
        return True
    final_line = _final_visible_line(reply)
    final_compact = "".join(final_line.split())
    if not final_compact.startswith("你"):
        return False
    return any(marker in final_compact for marker in (
        "说", "发", "给", "补", "提供", "继续", "接着", "选", "定", "看",
    ))


def _final_visible_line(reply: str) -> str:
    lines = [
        line.strip(" \t-•")
        for line in (reply or "").splitlines()
        if line.strip(" \t-•")
    ]
    return lines[-1] if lines else ""
