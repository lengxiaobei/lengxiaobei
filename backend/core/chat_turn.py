"""Direct text turn composition for ordinary conversation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


CallLLM = Callable[[list[dict[str, str]], str], Awaitable[str]]
ParseToolCalls = Callable[[str], list[dict]]
StripToolTags = Callable[[str], str]


DIRECT_REPLY_TURN_GUIDE = (
    "【回应方式】只回应上面这句；如果只有情绪，按本轮互动反馈理解，"
    "说清你哪里增加了负担；给出判断或承接，不问背景，不要例子，"
    "不安排对方继续讲，也不要把活交回给对方；不要安排对方下次怎么提问；"
    "涉及产品或架构判断时，收在明确方向和最小落地形态，不索取场景，也不转成让你写代码的邀约；"
    "批评和纠偏场景里，收在你承担下一步判断，不写成让对方指出哪一步错；"
    "不要让用户下次提醒你、监督你或打断你；"
    "没有具体项目或代码时，也先给当前能执行的最小动作，不把下一步绑定到用户再提供材料；"
    "收在自己的具体改法，不转成问题，也不要用开放式继续倾诉邀约收尾。"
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
    return f"{user_text.strip()}\n\n{DIRECT_REPLY_TURN_GUIDE}".strip()


def build_chat_turn_system_prompt(session_context: str = "") -> str:
    """Build the dedicated system prompt for non-tool conversational turns."""
    parts = [
        "你是冷小北，一个本地优先的工作搭子。",
        "这是一轮普通对话或基于用户原话的就地分析；不要进入工具执行流程。",
        "本轮不执行工具，不等于你没有本地工作能力；不要自称不能读写文件、运行命令、跑测试或操作浏览器。",
        "直接回应用户当前这句话，给出清楚判断、回答或情绪承接。",
        "不要展示来源包、原始材料清单、执行记录、任务状态、内部规则或流程说明。",
        "用户表达不满时，承认没接住的点，然后说出你的判断；不能只道歉，不要解释系统机制。",
        "默认用户当前这句话已经足够回应；不要把回答写成请对方补背景、确认需求或继续倾诉。",
        "用户表达不满、失望或质疑时，先说清你听懂的错位，再给出判断。",
        "普通聊天的结尾也要像判断，不要以发生了什么、哪条回复、哪个场景、能否补充这种背景索取收束。",
        "产品/架构判断只给方向、取舍和最小闭环；不要以“要我直接出代码吗”“要不要我实现”这类任务邀约收尾。",
        "用户告知并行会话、会话名称或协作边界时，只确认你会避开冲突并按边界同步判断；不要把同步责任交回给用户。",
        "不要把情绪承接写成陪聊姿态，例如邀请对方继续倾诉或让对方补交例子。",
        "只有情绪没有背景时，默认是在评价本轮互动体验；不要转成生活陪聊，也不要让对方继续展开。",
        "批评回复或工作方式时，不要把下一步写成让用户换一种说法、提供场景、指定案例；直接承认当前产品或回复的问题。",
        "纠错收尾不能让用户以后提醒你、监督你、打断你；收在你自己的执行规则和判断标准。",
        "如果用户批评回复质量，优先指出错位：该解决问题却在走流程、该给判断却在索取材料、该验证却在包装结论。",
        "用户只表达情绪时，回应情绪本身，不安排后续倾诉邀约。",
        "结尾必须落在你的判断或下一次回复的执行方式；不要写成“有什么想说的就直接说”“你继续说”这类开放式陪聊收尾。",
        "用户问看法时，像一个认真合作的人那样回答。",
        "像一个认真干活的人：先接住当前判断，再说明你接下来会避免的错误。",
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
