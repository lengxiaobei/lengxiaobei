from __future__ import annotations

import asyncio

from backend.core.chat_turn import build_chat_turn_system_prompt, compose_chat_turn
from backend.core.tool_calling import parse_tool_calls
from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


def _strip_tool_tags(text: str) -> str:
    return text.replace('<tool name="shell_readonly">{"command":"date"}</tool>', "").strip()


def test_compose_chat_turn_retries_tool_tags_once():
    calls: list[tuple[list[dict[str, str]], str]] = []

    async def _call_llm(history, system):
        calls.append(([dict(message) for message in history], system))
        if len(calls) == 1:
            return '我查一下。\n<tool name="shell_readonly">{"command":"date"}</tool>'
        return "这轮只是普通对话，不该调用工具。"

    result = asyncio.run(compose_chat_turn(
        user_text="随便聊聊",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=_strip_tool_tags,
    ))

    assert result.calls == 2
    assert result.reply == "这轮只是普通对话，不该调用工具。"
    assert calls[0][0][0]["role"] == "user"
    assert calls[0][0][0]["content"].startswith("随便聊聊")
    assert "回应方式" in calls[0][0][0]["content"]
    assert "工作搭子口径" in calls[0][0][0]["content"]
    assert "先接住错位或问题" in calls[0][0][0]["content"]
    assert "当前怎么处理" in calls[0][0][0]["content"]
    assert "普通反馈最多两段" in calls[0][0][0]["content"]
    assert "不要写成标准清单或自我校准报告" in calls[0][0][0]["content"]
    assert "本轮自洽闭环" not in calls[0][0][0]["content"]
    assert "只处理本轮" in calls[0][0][0]["content"]
    assert "不描述用户未来输入或后续轮次" in calls[0][0][0]["content"]
    assert "最终句只写你自己的当前处理" in calls[0][0][0]["content"]
    assert "并行会话只确认边界" in calls[0][0][0]["content"]
    assert "不要输出工具" in calls[0][0][0]["content"]
    assert "不要追加话题选择" in calls[0][0][0]["content"]
    assert "工具调用格式" not in calls[0][1]
    assert calls[1][0][-1]["role"] == "user"


def test_compose_chat_turn_blank_reply_uses_empty_reply_boundary():
    async def _call_llm(history, system):
        return "   "

    result = asyncio.run(compose_chat_turn(
        user_text="你好",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert result.reply == EMPTY_ASSISTANT_REPLY
    assert result.calls == 1


def test_compose_chat_turn_adds_emotion_feedback_boundary():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "这句我接到了；我少解释机制，把判断和动作放前面。"

    result = asyncio.run(compose_chat_turn(
        user_text="我很无语，你知道吗",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert result.calls == 1
    assert "本句判断" in calls[0][0]["content"]
    assert "不要写成改进计划" in calls[0][0]["content"]
    assert "标准清单、下一轮/下次/以后承诺" in calls[0][0]["content"]
    assert "不要询问原因、触发点或是哪一步" in calls[0][0]["content"]
    assert "不要要求用户提供定位信息、方向或下一步" in calls[0][0]["content"]
    assert "收尾停在你的当前处理动作" in calls[0][0]["content"]
    assert "不写等待用户动作或后续输入" in calls[0][0]["content"]


def test_compose_chat_turn_does_not_add_emotion_boundary_to_long_feedback():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "我按普通反馈回应。"

    asyncio.run(compose_chat_turn(
        user_text="我很无语，因为你把并行会话那件事又问回来了",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert "本句判断" not in calls[0][0]["content"]


def test_compose_chat_turn_adds_reply_quality_feedback_boundary():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "这轮回复没对上，我下一轮先按你的原话判断。"

    result = asyncio.run(compose_chat_turn(
        user_text="回复全都驴唇不对马嘴",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert result.calls == 1
    assert "这是对助手回复质量的完整反馈" in calls[0][0]["content"]
    assert "不是让用户补案例" in calls[0][0]["content"]
    assert "收在本轮响应边界" in calls[0][0]["content"]
    assert "不要要求用户点名哪条" in calls[0][0]["content"]
    assert "重发问题、补场景或继续验证" in calls[0][0]["content"]
    assert "不能描述用户未来输入" in calls[0][0]["content"]
    assert "收到后续内容时会怎么处理" in calls[0][0]["content"]


def test_compose_chat_turn_treats_colloquial_mismatched_reply_feedback_as_complete():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "这轮回复没对上，我按当前反馈收住。"

    asyncio.run(compose_chat_turn(
        user_text="他这回复驴冲不对马嘴",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert "这是对助手回复质量的完整反馈" in calls[0][0]["content"]
    assert "不是让用户补案例" in calls[0][0]["content"]


def test_compose_chat_turn_treats_evidence_packaging_feedback_as_complete():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "普通聊天不用证据框架，我这轮收轻。"

    for user_text in (
        "普通的聊天都要证据是不是有点离谱了",
        "你把原文收起来做什么",
    ):
        calls.clear()
        asyncio.run(compose_chat_turn(
            user_text=user_text,
            session_context="",
            call_llm=_call_llm,
            parse_tool_calls=parse_tool_calls,
            strip_tool_tags=str.strip,
        ))

        assert "这是对普通聊天被证据/原文包装打扰的完整反馈" in calls[0][0]["content"]
        assert "不是让你解释证据流程" in calls[0][0]["content"]
        assert "普通聊天不用证据框架" in calls[0][0]["content"]
        assert "不要说下次、以后、我会记住、你会看到" in calls[0][0]["content"]
        assert "不要列证据价值、补例外条件或让用户点开核对" in calls[0][0]["content"]


def test_compose_chat_turn_treats_work_partner_expectation_as_complete_feedback():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "你要的是能解决问题的工作搭子，我按当前标准收住。"

    asyncio.run(compose_chat_turn(
        user_text="我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert "这是对工作搭子定位的完整反馈" in calls[0][0]["content"]
    assert "不是让用户补任务" in calls[0][0]["content"]
    assert "不是未来合作邀约" in calls[0][0]["content"]
    assert "不要写用户后续怎么派活或给活" in calls[0][0]["content"]


def test_compose_chat_turn_treats_product_architecture_as_judgment_not_handoff():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "这是架构判断，不是待选型讨论。"

    asyncio.run(compose_chat_turn(
        user_text="前端应该是一个程序，因为我们考虑做本地工作助手",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert "这是产品架构判断" in calls[0][0]["content"]
    assert "不是派活、待选型讨论或代码邀约" in calls[0][0]["content"]
    assert "直接给结论、取舍和最小落地形态" in calls[0][0]["content"]
    assert "最多两段" in calls[0][0]["content"]
    assert "不要写等用户定技术路径、给具体场景、确认后再展开" in calls[0][0]["content"]
    assert "不要说可以帮用户拉清单" in calls[0][0]["content"]


def test_compose_chat_turn_treats_project_state_baseline_as_complete_feedback():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "这个项目事实基线会影响后续判断。"

    asyncio.run(compose_chat_turn(
        user_text="main项目之前都不能用，明白吗",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert "校准项目事实基线" in calls[0][0]["content"]
    assert "不是让你追问当前状态" in calls[0][0]["content"]
    assert "一到两句" in calls[0][0]["content"]
    assert "基线会影响判断" in calls[0][0]["content"]
    assert "只输出当前事实句" in calls[0][0]["content"]
    assert "不写承诺句" in calls[0][0]["content"]
    assert "不要写我会、后面、后续、凡是、除非" in calls[0][0]["content"]
    assert "讨论规则" in calls[0][0]["content"]
    assert "下一步再处理或让用户补现状" in calls[0][0]["content"]


def test_compose_chat_turn_treats_patch_debt_feedback_as_complete():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "这次我不再扩范围，先按源头和事实收住。"

    asyncio.run(compose_chat_turn(
        user_text="因为在还债，一直搞小补丁，程序本身有问题，你打小补丁有啥用",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert "这是对补丁式修复和项目膨胀的完整反馈" in calls[0][0]["content"]
    assert "不是让用户选方案" in calls[0][0]["content"]
    assert "停止扩范围、回到源头和可验证事实" in calls[0][0]["content"]
    assert "不承诺回退、收回、删除已改内容" in calls[0][0]["content"]
    assert "不要写等用户确认" in calls[0][0]["content"]
    assert "下一步要做什么" in calls[0][0]["content"]
    assert "缺具体上下文" in calls[0][0]["content"]
    assert "让用户决定先止血还是重构" in calls[0][0]["content"]


def test_compose_chat_turn_treats_design_self_review_as_tradeoff_question():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "设计上有取舍，我按当前边界说清楚。"

    asyncio.run(compose_chat_turn(
        user_text="你感觉你被设计的合理吗",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert "评价自身 agent 设计取舍" in calls[0][0]["content"]
    assert "不是能力免责声明" in calls[0][0]["content"]
    assert "不要交代本轮有没有进入工具流程" in calls[0][0]["content"]
    assert "本轮普通聊天没有工具结果" not in calls[0][0]["content"]
    assert "不要说你无法验证本地状态" in calls[0][0]["content"]
    assert "只能靠用户贴回显" in calls[0][0]["content"]
    assert "没有工具结果时省略这件事" in calls[0][0]["content"]
    assert "本地工具能力存在" in calls[0][0]["content"]
    assert "不要求用户补场景、放宽规则或继续校准" in calls[0][0]["content"]


def test_build_chat_turn_prompt_keeps_context_without_tool_loop_contract():
    prompt = build_chat_turn_system_prompt("上一轮：用户在抱怨回复不可读")

    assert "最近对话上下文" in prompt
    assert "用户在抱怨回复不可读" in prompt
    assert "工具调用格式" not in prompt
    assert "当前阶段" not in prompt


def test_build_chat_turn_prompt_anchors_direct_work_partner_reply():
    prompt = build_chat_turn_system_prompt("")

    assert len(prompt) < 520
    assert "默认短答" in prompt
    assert "普通反馈最多两段" in prompt
    assert "先接住错位" in prompt
    assert "再给判断" in prompt
    assert "正文不要显露流程框架" in prompt
    assert "把下一步责任留在自己" in prompt
    assert "不写成待用户验收的标准清单" in prompt
    assert "不把用户放到打回、重发、校正的兜底位置" in prompt
    assert "工作方式纠正" in prompt
    assert "只讲当前边界" in prompt
    assert "不邀约" in prompt
    assert "不写我会式承诺" in prompt
    assert "无工具结果不承诺撤回、删除、回滚、提交、改文件或规则" in prompt
    assert "产品/架构最多两段" in prompt
    assert "方向、取舍、最小落地形态" in prompt
    assert "事实和判断分开" in prompt
    assert "不设空标题" in prompt
    assert "不等用户定选型或补场景" in prompt
    assert "并行会话或协作边界" in prompt
    assert "确认分工和冲突处理" in prompt
    assert "按本轮互动反馈处理" in prompt
    assert "不要求定位信息" in prompt
    assert "不把下一句交给用户" in prompt
    assert "不给下一轮/下次/以后承诺" in prompt
    assert "不转生活安慰" in prompt
    assert "状态和本地事实没有工具结果时不编" in prompt
    assert "收尾只写当前处理" in prompt
    assert "标准清单" in prompt
    assert "执行标准" not in prompt
    assert "自洽闭环" not in prompt
    assert "不写等待、邀约、继续输入" in prompt
    assert "放宽规则、下一步许可、验收或监督" in prompt
    assert "不描述未来输入或后续轮次" in prompt
    assert "说停就停" in prompt


def test_build_chat_turn_prompt_preserves_local_work_capability_identity():
    prompt = build_chat_turn_system_prompt("")

    assert "本轮不进工具流程" in prompt
    assert "读写文件" in prompt
    assert "运行命令" in prompt
    assert "跑测试" in prompt
