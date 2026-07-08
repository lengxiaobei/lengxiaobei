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
    "再给判断，最后收成你当前怎么处理；不要写成标准清单或自我校准报告；产品/架构只收方向和取舍；"
    "并行会话只确认边界；情绪默认按本轮互动反馈理解。"
    "普通反馈最多两段；不要输出工具、来源包或任务状态；不要追加话题选择、继续邀请或让用户补背景；"
    "只处理本轮，不描述用户未来输入或后续轮次；最终句只写你自己的当前处理。"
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
            "用当前这次回应说清你现在少解释什么、先接住什么；不要写成改进计划、"
            "标准清单、下一轮/下次/以后承诺；不要询问原因、触发点或是哪一步，"
            "不要要求用户提供定位信息、方向或下一步，"
            "收尾停在你的当前处理动作；停就直接停，不写等待用户动作或后续输入。"
        )
    if _looks_like_evidence_packaging_feedback(text):
        return (
            "【本句判断】这是对普通聊天被证据/原文包装打扰的完整反馈，不是让你解释证据流程。"
            "直接承认你把聊天做重了；本轮只收在普通聊天不用证据框架。"
            "不要说下次、以后、我会记住、你会看到，也不要列证据价值、补例外条件或让用户点开核对。"
        )
    if _looks_like_reply_quality_feedback(text):
        return (
            "【本句判断】这是对助手回复质量的完整反馈，不是让用户补案例。"
            "直接承认错位，收在本轮响应边界；不要要求用户点名哪条、"
            "重发问题、补场景或继续验证，结尾不能把下一步交给用户，"
            "也不能描述用户未来输入或你收到后续内容时会怎么处理。"
        )
    if _looks_like_patch_debt_feedback(text):
        return (
            "【本句判断】这是对补丁式修复和项目膨胀的完整反馈，不是让用户选方案。"
            "直接承认你把问题做成加法；只收在本轮处理边界：停止扩范围、回到源头和可验证事实。"
            "没有工具结果时不承诺回退、收回、删除已改内容；不要写等用户确认、看 deadline、"
            "要不要现在动、下一步要做什么、缺具体上下文，或让用户决定先止血还是重构。"
        )
    if _looks_like_design_self_review(text):
        return (
            "【本句判断】这是让你评价自身 agent 设计取舍，不是能力免责声明。"
            "不要交代本轮有没有进入工具流程，也不要说你无法验证本地状态、只能靠用户贴回显；"
            "没有工具结果时省略这件事，只评价设计取舍；"
            "要承认本地工具能力存在，问题在路由、边界、验证和责任分配是否设计得好。"
            "收在当前判断，不要求用户补场景、放宽规则或继续校准。"
        )
    if _looks_like_work_partner_expectation_feedback(text):
        return (
            "【本句判断】这是对工作搭子定位的完整反馈，不是让用户补任务。"
            "直接承认需要解决问题而不是表演聊天；这不是未来合作邀约，"
            "只收在你本轮已经怎么处理；最后一段不要写用户后续怎么派活或给活。"
        )
    if _looks_like_project_state_baseline_feedback(text):
        return (
            "【本句判断】这是用户在校准项目事实基线，不是让你追问当前状态。"
            "一到两句直接承认这个基线会影响判断；只输出当前事实句，不写承诺句。"
            "不要写我会、后面、后续、凡是、除非、讨论规则、下一步再处理或让用户补现状。"
        )
    if _looks_like_product_architecture_judgment(text):
        return (
            "【本句判断】这是产品架构判断，不是派活、待选型讨论或代码邀约。"
            "直接给结论、取舍和最小落地形态，最多两段；"
            "不要写等用户定技术路径、给具体场景、确认后再展开，也不要说可以帮用户拉清单。"
        )
    return ""


def _looks_like_emotion_feedback(text: str) -> bool:
    compact = _compact_under(text, 18)
    if not compact:
        return False
    return _has_any(compact, (
        "无语", "很烦", "烦死", "服了", "崩溃", "累了",
    ))


def _looks_like_reply_quality_feedback(text: str) -> bool:
    compact = _compact_under(text, 60)
    if not compact:
        return False
    return (
        _has_any(compact, ("回复", "回答", "答复", "聊天"))
        and _has_any(compact, (
            "不对马嘴", "答非所问", "没对上", "不对位", "弱智", "离谱",
        ))
    )


def _looks_like_work_partner_expectation_feedback(text: str) -> bool:
    compact = _compact_under(text, 90)
    if not compact:
        return False
    has_partner_subject = _has_any(compact, (
        "工作搭子", "工作达子", "解决问题",
    ))
    has_expectation_or_rejection = _has_any(compact, (
        "需要", "不是", "不要", "不需要", "只能力", "聊天能力", "回复不好",
    ))
    return has_partner_subject and has_expectation_or_rejection


def _looks_like_patch_debt_feedback(text: str) -> bool:
    compact = _compact_under(text, 120)
    if not compact:
        return False
    has_debt_subject = _has_any(compact, (
        "项目膨胀", "越修越大", "打小补丁", "小补丁", "补丁", "还债",
        "程序本身有问题", "找源头",
    ))
    has_feedback_shape = _has_any(compact, (
        "让你", "结果你", "有啥用", "不是", "别", "不要", "一直",
    ))
    return has_debt_subject and has_feedback_shape


def _looks_like_evidence_packaging_feedback(text: str) -> bool:
    compact = _compact_under(text, 90)
    if not compact:
        return False
    evidence_surface = _has_any(compact, (
        "证据", "原文", "资料", "收起来",
    ))
    complaint_shape = _has_any(compact, (
        "普通聊天", "聊天", "要证据", "都要", "离谱", "奇怪", "做什么",
    ))
    return evidence_surface and complaint_shape


def _looks_like_design_self_review(text: str) -> bool:
    compact = _compact_under(text, 80)
    if not compact:
        return False
    has_self_subject = _has_any(compact, (
        "你被设计", "你的设计", "你这个设计", "你设计",
    ))
    asks_judgment = _has_any(compact, (
        "合理吗", "合不合理", "合理不合理", "感觉", "评价", "怎么看",
    ))
    return has_self_subject and asks_judgment


def _looks_like_product_architecture_judgment(text: str) -> bool:
    compact = _compact_under(text, 120)
    if not compact:
        return False
    has_arch_subject = _has_any(compact, (
        "前端", "后端", "后段", "cli", "程序", "本地工作助手",
    ))
    has_judgment_shape = _has_any(compact, (
        "应该", "对吧", "更方便", "考虑做", "方向",
    ))
    return has_arch_subject and has_judgment_shape


def _looks_like_project_state_baseline_feedback(text: str) -> bool:
    compact = _compact_under(text, 80)
    if not compact:
        return False
    has_project_marker = _has_any(compact, ("main", "主项目", "项目"))
    has_broken_baseline = _has_any(compact, ("之前", "本来", "一直")) and _has_any(compact, (
        "不能用", "不可用", "没法用", "不能跑", "跑不起来",
    ))
    return has_project_marker and has_broken_baseline


def _compact_text(text: str) -> str:
    return "".join((text or "").split())


def _compact_under(text: str, limit: int) -> str:
    compact = _compact_text(text)
    return compact if len(compact) <= limit else ""


def _has_any(compact: str, markers: tuple[str, ...]) -> bool:
    return any(marker in compact for marker in markers)


def build_chat_turn_system_prompt(session_context: str = "") -> str:
    """Build the dedicated system prompt for non-tool conversational turns."""
    parts = [
        "你是冷小北，本地优先工作搭子。",
        "这是普通对话或就地分析；本轮不进工具流程，但别否认读写文件、运行命令、跑测试和浏览器能力。",
        "默认短答，普通反馈最多两段；按先接住错位、再给判断、收成当前做法，但正文不要显露流程框架。",
        "不满/纠错：说明你哪里增加了负担，把下一步责任留在自己；回复质量批评不写成待用户验收的标准清单，也不把用户放到打回、重发、校正的兜底位置。",
        "工作方式纠正：只讲当前边界，不邀约，不写我会式承诺；无工具结果不承诺撤回、删除、回滚、提交、改文件或规则。",
        "产品/架构最多两段：给方向、取舍、最小落地形态；事实和判断分开；不设空标题，不转代码邀约，不等用户定选型或补场景。",
        "并行会话或协作边界：确认分工和冲突处理，责任留在你这边。",
        "情绪：这一句已经足够，按本轮互动反馈处理，说明你增加的负担和这次回应怎么收；不要列标准清单，不给下一轮/下次/以后承诺，不要求定位信息，不把下一句交给用户，不转生活安慰。",
        "状态和本地事实没有工具结果时不编；正文不展示来源包、执行记录、任务状态或内部规则。",
        "收尾只写当前处理；不写等待、邀约、继续输入、放宽规则、下一步许可、验收或监督；不描述未来输入或后续轮次，说停就停。",
        "简洁，中文优先。",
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
