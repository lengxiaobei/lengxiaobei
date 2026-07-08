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
    assert "不问背景" in calls[0][0][0]["content"]
    assert "产品或架构判断" in calls[0][0][0]["content"]
    assert "不索取场景" in calls[0][0][0]["content"]
    assert "让你写代码的邀约" in calls[0][0][0]["content"]
    assert "承担下一步判断" in calls[0][0][0]["content"]
    assert "对方指出哪一步错" in calls[0][0][0]["content"]
    assert "监督你" in calls[0][0][0]["content"]
    assert "当前能执行的最小动作" in calls[0][0][0]["content"]
    assert "不把下一步绑定到用户再提供材料" in calls[0][0][0]["content"]
    assert "开放式继续倾诉邀约" in calls[0][0][0]["content"]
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


def test_build_chat_turn_prompt_keeps_context_without_tool_loop_contract():
    prompt = build_chat_turn_system_prompt("上一轮：用户在抱怨回复不可读")

    assert "最近对话上下文" in prompt
    assert "用户在抱怨回复不可读" in prompt
    assert "工具调用格式" not in prompt
    assert "当前阶段" not in prompt


def test_build_chat_turn_prompt_anchors_direct_work_partner_reply():
    prompt = build_chat_turn_system_prompt("")

    assert "默认用户当前这句话已经足够回应" in prompt
    assert "补背景" in prompt
    assert "确认需求" in prompt
    assert "听懂的错位" in prompt
    assert "背景索取" in prompt
    assert "产品/架构判断" in prompt
    assert "任务邀约收尾" in prompt
    assert "并行会话" in prompt
    assert "同步责任" in prompt
    assert "评价本轮互动体验" in prompt
    assert "开放式陪聊收尾" in prompt
    assert "下一次回复的执行方式" in prompt
    assert "打断你" in prompt
    assert "执行规则和判断标准" in prompt
    assert "换一种说法" in prompt
    assert "该解决问题却在走流程" in prompt
    assert "认真干活的人" in prompt


def test_build_chat_turn_prompt_preserves_local_work_capability_identity():
    prompt = build_chat_turn_system_prompt("")

    assert "不等于你没有本地工作能力" in prompt
    assert "不能读写文件" in prompt
    assert "跑测试" in prompt
