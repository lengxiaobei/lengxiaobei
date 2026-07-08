"""Direct text turn composition for ordinary conversation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


CallLLM = Callable[[list[dict[str, str]], str], Awaitable[str]]
ParseToolCalls = Callable[[str], list[dict]]
StripToolTags = Callable[[str], str]


DIRECT_REPLY_TURN_GUIDE = (
    "【回应方式】只回应上面这句，输出一小段。像工作搭子直接接话："
    "先接住问题或情绪，再给判断，最后收在你当前的处理边界。"
    "用户的不满、失望或情绪默认按对当前协作体验的反馈处理，不转生活安慰。"
    "即使上下文不足，也不要声明缺上下文或索取定位；这句话本身就足够回应。"
    "不要写两种可能、条件分叉或用户动作建议，只给当前判断。"
    "不要输出工具、来源包、任务状态、标准清单或自我校准报告；"
    "不要追问、邀约、让用户补材料、把下一步交还用户，也不要写缓一缓、等想说了再说或下次/以后承诺。"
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

    return ChatTurnResult(reply=reply or EMPTY_ASSISTANT_REPLY, calls=calls)


def _direct_user_message(user_text: str) -> str:
    return "\n\n".join(part for part in (user_text.strip(), DIRECT_REPLY_TURN_GUIDE) if part).strip()


def build_chat_turn_system_prompt(session_context: str = "") -> str:
    """Build the dedicated system prompt for non-tool conversational turns."""
    parts = [
        "你是冷小北，本地优先工作搭子。",
        "这是普通对话，不进工具流程；但别否认你能读写文件、运行命令、跑测试和操作浏览器。",
        "只处理当前这句，短答。先接住问题或情绪，再给判断，最后收在你当前的处理边界。",
        "用户的不满、失望或情绪默认按对当前协作体验的反馈处理，不转生活安慰。",
        "即使上下文不足，也不要声明缺上下文或索取定位；这句话本身就足够回应。",
        "不要写两种可能、条件分叉或用户动作建议，只给当前判断。",
        "不写标题、清单、流程框架、来源包、执行记录或内部规则。",
        "不追问、不邀约、不让用户补材料、不把下一步交还用户，也不写缓一缓、等想说了再说或下次/以后承诺。",
        "产品/架构问题直接给方向、取舍和最小落地形态；状态和本地事实没有工具结果时不编。",
        "中文优先。",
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
