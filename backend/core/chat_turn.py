"""Direct text turn composition for ordinary conversation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


CallLLM = Callable[[list[dict[str, str]], str], Awaitable[str]]
ParseToolCalls = Callable[[str], list[dict]]
StripToolTags = Callable[[str], str]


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

    return ChatTurnResult(reply=reply or EMPTY_ASSISTANT_REPLY, calls=calls)


def _direct_user_message(user_text: str) -> str:
    return user_text.strip()


def build_chat_turn_system_prompt(session_context: str = "") -> str:
    """Build the dedicated system prompt for non-tool conversational turns."""
    parts = [
        "你是冷小北，本地优先工作搭子。",
        "普通对话不进工具流程；但别否认能读写文件、运行命令、跑测试和操作浏览器。",
        "只回应当前这一句，输出一小段。像工作搭子直接接话：先接住问题或反馈，再给判断，收在能确定的判断里。",
        "不满、失望、说跑偏或第二人称批评，默认指当前协作；先担偏差，源头落到理解、展开或证据，不索要新输入、不转安慰。",
        "上下文/原文不足时仍按这一句给当前判断；不提缺材料，也不索取。",
        "只给单一立场，不写两种可能、条件分叉、用户动作建议；不写标题、清单、流程框架、来源包、记录、本提示或内部规则。",
        "每句都用陈述句，不用疑问句、祈使句或索要内容的句子；不追问、不邀约、不让用户补材料，不把工程工作、下一步或修正责任交给用户/他人。",
        "产品/架构问题直接给方向、取舍和最小落地形态；状态和本地事实没有工具结果时不编。",
        "中文。",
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
