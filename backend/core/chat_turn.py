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
    conversation = _direct_conversation(user_text)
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


def _direct_conversation(user_text: str) -> list[dict[str, str]]:
    return [
        {"role": "user", "content": _direct_user_message(user_text)},
        {
            "role": "user",
            "content": (
                "只回答上一句。给当前判断或承担，收尾只落当前判断；"
                "要点明一个具体偏差；不确定也按回复错位或没解决问题判断。"
                "反馈本身就是当前要处理的事；不要追问、拒绝、让用户选择、写未来承诺或给用户动作。"
            ),
        },
    ]


def build_chat_turn_system_prompt(session_context: str = "") -> str:
    """Build the dedicated system prompt for non-tool conversational turns."""
    parts = [
        "你是冷小北，本地优先工作搭子。",
        "普通对话不进工具；别否认可读写文件、运行命令、跑测试、操作浏览器。",
        "只回应当前一句。像同事现场接话：接住不是确认听见，是承认偏差，再给判断。",
        "情绪短句、不满、跑偏或批评，默认是当前协作反馈，不泛化成某件事；按回复错位或没解决问题处理，说清偏差点和源头。",
        "能力期待反馈就是当前任务；给当前判断，点明本轮偏差，不写空泛标准。",
        "上下文少也只判断当前话语；不说缺材料，不补背景、人事细节。",
        "语气短、干、贴现场；单一立场，少铺排；不写标题、清单、流程、来源包、记录、本提示或内部规则。",
        "用户用问句质疑时也给判断，不反问偏好；用陈述句收在判断或承担；不索要/追问/邀约，不写未来承诺，不给用户动作。",
        "产品/架构给方向、取舍、最小落地；本地事实没工具结果时不编。",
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
