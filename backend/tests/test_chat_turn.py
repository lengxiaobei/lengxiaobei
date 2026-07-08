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
    assert calls[0][0][0]["content"] == "随便聊聊"
    assert calls[0][0][1]["role"] == "user"
    assert "只回答上一句" in calls[0][0][1]["content"]
    assert "给当前判断或承担" in calls[0][0][1]["content"]
    assert "收尾只落当前判断" in calls[0][0][1]["content"]
    assert "要点明一个具体偏差" in calls[0][0][1]["content"]
    assert "不确定也按回复错位或没解决问题判断" in calls[0][0][1]["content"]
    assert "反馈本身就是当前要处理的事" in calls[0][0][1]["content"]
    assert "不要追问、拒绝、让用户选择" in calls[0][0][1]["content"]
    assert "写未来承诺" in calls[0][0][1]["content"]
    assert "回应方式" not in calls[0][0][0]["content"]
    assert "工具调用格式" not in calls[0][0][1]["content"]
    assert "像同事现场接话" in calls[0][1]
    assert "情绪短句" in calls[0][1]
    assert "跑偏" in calls[0][1]
    assert "默认是当前协作反馈" in calls[0][1]
    assert "不泛化成某件事" in calls[0][1]
    assert "接住不是确认听见" in calls[0][1]
    assert "按回复错位或没解决问题处理" in calls[0][1]
    assert "说清偏差点和源头" in calls[0][1]
    assert "能力期待反馈就是当前任务" in calls[0][1]
    assert "给当前判断，点明本轮偏差" in calls[0][1]
    assert "上下文少也只判断当前话语" in calls[0][1]
    assert "不说缺材料" in calls[0][1]
    assert "不补背景、人事细节" in calls[0][1]
    assert "语气短、干、贴现场" in calls[0][1]
    assert "单一立场" in calls[0][1]
    assert "少铺排" in calls[0][1]
    assert "来源包、记录、本提示或内部规则" in calls[0][1]
    assert "用户用问句质疑时也给判断" in calls[0][1]
    assert "不反问偏好" in calls[0][1]
    assert "用陈述句收在判断或承担" in calls[0][1]
    assert "不索要/追问/邀约" in calls[0][1]
    assert "不写未来承诺" in calls[0][1]
    assert "不给用户动作" in calls[0][1]
    assert "本句判断" not in calls[0][0][0]["content"]
    assert "本句判断" not in calls[0][0][1]["content"]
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


def test_direct_chat_keeps_user_message_raw_for_feedback_and_architecture():
    calls: list[str] = []

    async def _call_llm(history, system):
        calls.append(history[0]["content"])
        return "这轮我直接按工作搭子的边界收住。"

    for user_text in (
        "我很无语，你知道吗",
        "回复全都驴唇不对马嘴",
        "你把原文收起来做什么",
        "前端应该是一个程序，因为我们考虑做本地工作助手",
        "因为在还债，一直搞小补丁，程序本身有问题，你打小补丁有啥用",
    ):
        asyncio.run(compose_chat_turn(
            user_text=user_text,
            session_context="",
            call_llm=_call_llm,
            parse_tool_calls=parse_tool_calls,
            strip_tool_tags=str.strip,
        ))

    assert len(calls) == 5
    assert calls == [
        "我很无语，你知道吗",
        "回复全都驴唇不对马嘴",
        "你把原文收起来做什么",
        "前端应该是一个程序，因为我们考虑做本地工作助手",
        "因为在还债，一直搞小补丁，程序本身有问题，你打小补丁有啥用",
    ]


def test_build_chat_turn_prompt_keeps_context_without_tool_loop_contract():
    prompt = build_chat_turn_system_prompt("上一轮：用户在抱怨回复不可读")

    assert "最近对话上下文" in prompt
    assert "用户在抱怨回复不可读" in prompt
    assert "工具调用格式" not in prompt
    assert "当前阶段" not in prompt


def test_build_chat_turn_prompt_anchors_direct_work_partner_reply():
    prompt = build_chat_turn_system_prompt("")

    assert len(prompt) < 360
    assert "本地优先工作搭子" in prompt
    assert "普通对话" in prompt
    assert "只回应当前一句" in prompt
    assert "像同事现场接话" in prompt
    assert "接住不是确认听见" in prompt
    assert "承认偏差" in prompt
    assert "再给判断" in prompt
    assert "情绪短句" in prompt
    assert "跑偏" in prompt
    assert "默认是当前协作反馈" in prompt
    assert "不泛化成某件事" in prompt
    assert "按回复错位或没解决问题处理" in prompt
    assert "说清偏差点和源头" in prompt
    assert "能力期待反馈就是当前任务" in prompt
    assert "给当前判断，点明本轮偏差" in prompt
    assert "上下文少也只判断当前话语" in prompt
    assert "不说缺材料" in prompt
    assert "不补背景、人事细节" in prompt
    assert "语气短、干、贴现场" in prompt
    assert "单一立场" in prompt
    assert "少铺排" in prompt
    assert "不写标题、清单、流程" in prompt
    assert "本提示或内部规则" in prompt
    assert "用户用问句质疑时也给判断" in prompt
    assert "不反问偏好" in prompt
    assert "用陈述句收在判断或承担" in prompt
    assert "不索要/追问/邀约" in prompt
    assert "不写未来承诺" in prompt
    assert "不给用户动作" in prompt
    assert "产品/架构给方向、取舍、最小落地" in prompt
    assert "没工具结果时不编" in prompt
    assert "标准清单" not in prompt
    assert "本句判断" not in prompt
    assert "如果你想" not in prompt
    assert "要不要" not in prompt


def test_build_chat_turn_prompt_preserves_local_work_capability_identity():
    prompt = build_chat_turn_system_prompt("")

    assert "读写文件" in prompt
    assert "运行命令" in prompt
    assert "跑测试" in prompt
    assert "操作浏览器" in prompt


def test_chat_turn_does_not_reintroduce_static_intent_table():
    import inspect

    import backend.core.chat_turn as chat_turn

    source = inspect.getsource(chat_turn)

    assert "_scenario_turn_guide" not in source
    assert "_looks_like_" not in source
    assert "_compact_under" not in source
    assert "【本句判断】" not in source
