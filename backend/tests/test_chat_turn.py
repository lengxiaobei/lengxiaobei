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
    assert "最小闭环" in calls[0][0][0]["content"]
    assert "并行会话只确认边界" in calls[0][0][0]["content"]
    assert "不要输出工具" in calls[0][0][0]["content"]
    assert "够了就停在你的标准上" in calls[0][0][0]["content"]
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


def test_compose_chat_turn_retries_short_probe_once():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        if len(calls) == 1:
            return "怎么了？说来听听。"
        return "这句我该接住，不该把问题推回去；下一轮我先给判断，再给执行标准。"

    result = asyncio.run(compose_chat_turn(
        user_text="我很无语，你知道吗",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert result.calls == 2
    assert result.reply == "这句我该接住，不该把问题推回去；下一轮我先给判断，再给执行标准。"
    assert "没有形成回应" in calls[1][-1]["content"]
    assert "最后一句只写你的执行标准或本轮结论" in calls[1][-1]["content"]


def test_compose_chat_turn_retries_second_person_action_tail_once():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        if len(calls) == 1:
            return "这次是我把责任推回去了。\n\n你现在不用接着说，想说新的就直接说。"
        return "这次是我把责任推回去了；下一轮我先给判断，再把执行标准收清楚。"

    result = asyncio.run(compose_chat_turn(
        user_text="我很无语，你知道吗",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert result.calls == 2
    assert result.reply == "这次是我把责任推回去了；下一轮我先给判断，再把执行标准收清楚。"
    assert "尾句仍把动作放回对方" in calls[1][-1]["content"]


def test_compose_chat_turn_adds_emotion_feedback_boundary():
    calls: list[list[dict[str, str]]] = []

    async def _call_llm(history, system):
        calls.append([dict(message) for message in history])
        return "这轮是我增加了负担；下一轮我先给判断。"

    result = asyncio.run(compose_chat_turn(
        user_text="我很无语，你知道吗",
        session_context="",
        call_llm=_call_llm,
        parse_tool_calls=parse_tool_calls,
        strip_tool_tags=str.strip,
    ))

    assert result.calls == 1
    assert "本句判断" in calls[0][0]["content"]
    assert "不要要求用户提供定位信息、方向或下一步" in calls[0][0]["content"]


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


def test_build_chat_turn_prompt_keeps_context_without_tool_loop_contract():
    prompt = build_chat_turn_system_prompt("上一轮：用户在抱怨回复不可读")

    assert "最近对话上下文" in prompt
    assert "用户在抱怨回复不可读" in prompt
    assert "工具调用格式" not in prompt
    assert "当前阶段" not in prompt


def test_build_chat_turn_prompt_anchors_direct_work_partner_reply():
    prompt = build_chat_turn_system_prompt("")

    assert len(prompt) < 520
    assert "回复工作流" in prompt
    assert "先接住用户当前话里的错位" in prompt
    assert "再给清楚判断" in prompt
    assert "执行标准、最小闭环或当前结论" in prompt
    assert "不让用户提醒、监督、打断或重述需求" in prompt
    assert "方向、取舍和最小落地形态" in prompt
    assert "没有内容不设小标题" in prompt
    assert "并行会话或协作边界" in prompt
    assert "确认分工和冲突处理" in prompt
    assert "按本轮互动反馈处理" in prompt
    assert "不要求定位信息" in prompt
    assert "不区分上一轮还是新事" in prompt
    assert "不转生活安慰" in prompt
    assert "状态和本地事实没有工具结果时不编" in prompt
    assert "收尾句必须落在你的执行标准" in prompt
    assert "不要追加开放邀请" in prompt
    assert "不能以用户同意、继续输入、下一步许可或监督为条件" in prompt


def test_build_chat_turn_prompt_preserves_local_work_capability_identity():
    prompt = build_chat_turn_system_prompt("")

    assert "本轮不进工具流程" in prompt
    assert "读写文件" in prompt
    assert "运行命令" in prompt
    assert "跑测试" in prompt
