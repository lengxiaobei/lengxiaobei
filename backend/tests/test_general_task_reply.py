from __future__ import annotations

import asyncio
import logging

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.tests.helpers import MemoryStub


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


class _MemorySearchDispatcher:
    def __init__(self, results=None):
        self.results = results if results is not None else []

    async def dispatch(self, name, args):
        assert name == "memory_search"
        return {"ok": True, "tool": name, "result": self.results}


def _make_commander(llm_completer=None, dispatcher=None) -> Commander:
    return Commander(
        dispatcher=dispatcher or _Dispatcher(),
        memory=MemoryStub(),
        logger=logging.getLogger("test-general-task-reply"),
        tools={},
        llm_completer=llm_completer,
        config=AgentConfig(max_tool_rounds=4),
    )


def test_general_task_reply_is_compacted_to_user_readable_summary():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return '<tool name="shell_readonly">\n{"command": "pwd"}\n</tool>'
        return (
            "## 执行日志\n\n"
            "我先进入诊断阶段，然后调用 shell_readonly，接着准备继续分析。"
            "这里是一大段普通用户不需要阅读的内部过程说明。"
        )

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("跑一下当前文件结构检查", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["commands_run"] == ["pwd"]
    assert "只拿到了执行摘要，还没有形成可用结论：跑一下当前文件结构检查" in result["text"]
    assert "实际动作：" in result["text"]
    assert "执行细节：" not in result["text"]
    assert "运行了 1 项本地命令" in result["text"]
    assert "运行：pwd" not in result["text"]
    assert "处理完了：" not in result["text"]
    assert "## 执行日志" not in result["text"]
    assert "内部过程说明" not in result["text"]


def test_general_task_reply_compacts_raw_command_dump_and_permission_tail():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return '<tool name="shell_readonly">\n{"command": "pwd"}\n</tool>'
        return (
            "这轮卡在重复动作上，已经停止继续重复。\n"
            "我已经拿到一些执行结果，先把能确认的部分直接给你：\n\n"
            "- 命令输出：zsh:cd:1: no such file or directory: /tmp/missing\n\n"
            "建议下一步：跑一次端到端冒烟，把输出贴回来。要我跑吗？"
        )

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("跑一下当前文件结构检查", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert "跑一下当前文件结构检查" in result["text"]
    assert "实际动作：" in result["text"]
    assert "运行了 1 项本地命令" in result["text"]
    assert "命令输出" not in result["text"]
    assert "zsh:" not in result["text"]
    assert "贴回来" not in result["text"]
    assert "要我跑吗" not in result["text"]


def test_general_task_reply_keeps_raw_commands_only_when_record_requested():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return '<tool name="shell_readonly">\n{"command": "pwd"}\n</tool>'
        return "## 执行日志\n\n内部过程说明。"

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("检查当前文件结构，带上执行记录", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert "执行细节：" in result["text"]
    assert "运行：pwd" in result["text"]


def test_general_task_preserves_substantive_answer_after_tools():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return '<tool name="shell_readonly">\n{"command": "pwd"}\n</tool>'
        return "最可能的源头文件是 backend/core/prompting.py。下一步应该先把普通聊天从执行阶段提示里拆出来。"

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("找一个导致回复僵硬的源头文件", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert result["task_assessment"]["status"] in {"completed", "completed_unverified"}
    assert "backend/core/prompting.py" in result["text"]
    assert "下一步应该先把普通聊天" in result["text"]
    assert "处理完了：" not in result["text"]
    assert "执行细节：" not in result["text"]
    assert "运行：pwd" not in result["text"]


def test_general_task_includes_processing_record_only_when_requested():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return '<tool name="shell_readonly">\n{"command": "pwd"}\n</tool>'
        return "最可能的源头文件是 backend/core/prompting.py。普通聊天应该避开执行流程模板。"

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("找一个导致回复僵硬的源头文件，带上处理记录", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert "backend/core/prompting.py" in result["text"]
    assert "执行细节：" in result["text"]
    assert "运行：pwd" in result["text"]


def test_general_task_source_file_request_summarizes_from_evidence_when_model_stalls():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return (
                '<tool name="filesystem_read">\n'
                '{"path": "backend/core/prompting.py"}\n'
                '</tool>'
            )
        return "## 执行日志\n我读了文件，但还没形成结论。"

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("找一下冷小北回复僵硬最可能的源码入口，只要给一个文件名和一句理由。", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert "最可能的源头文件是 `backend/core/prompting.py`" in result["text"]
    assert "负责构造普通聊天" in result["text"]
    assert "工具循环" in result["text"]
    assert "任务收尾" in result["text"]
    assert "本轮读取过这个文件" not in result["text"]
    assert "执行细节：" not in result["text"]
    assert "## 执行日志" not in result["text"]


def test_memory_search_miss_does_not_punt_keywords_back_to_user():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return (
                '<tool name="memory_search">\n'
                '{"query": "八项原则", "limit": 5}\n'
                '</tool>'
            )
        return (
            "记忆里翻不到八项原则的正文。\n\n"
            "卡点：我现在只能搜到会话摘要级索引。给我一个最小信息我就能继续："
            "原会话关键词、时间点，或者你直接把这八条贴过来。"
        )

    cmd = _make_commander(
        llm_completer=fake_llm,
        dispatcher=_MemorySearchDispatcher(),
    )

    result = asyncio.run(cmd.handle_message("你去找找八项原则，其他会话里面有", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert result["task_assessment"]["evidence"]["tools_used"] == ["memory_search"]
    assert result["task_assessment"]["evidence"]["memory_queries"] == ["八项原则"]
    assert result["task_assessment"]["evidence"]["memory_results"] == []
    assert "没找到「八项原则」的可用正文" in result["text"]
    assert "当前记忆索引里没有能确认的内容" in result["text"]
    assert "给我一个最小信息" not in result["text"]
    assert "关键词" not in result["text"]
    assert "贴过来" not in result["text"]


def test_memory_search_self_hit_is_treated_as_miss_when_reply_punts():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return (
                '<tool name="memory_search">\n'
                '{"query": "八项原则", "limit": 5}\n'
                '</tool>'
            )
        return (
            "检索结果：没找到。命中的都只是当前的会话本身。"
            "如果你记得大概的会话名、关键词或者时间点，告诉我我再去找；"
            "或者直接把那八项贴出来。"
        )

    cmd = _make_commander(
        llm_completer=fake_llm,
        dispatcher=_MemorySearchDispatcher([
            {"type": "conversation", "summary": "你去找找八项原则，其他会话里面有"},
        ]),
    )

    result = asyncio.run(cmd.handle_message("你去找找八项原则，其他会话里面有", include_debug=True))

    assert result["task_assessment"]["evidence"]["memory_results"] == [
        "你去找找八项原则，其他会话里面有",
    ]
    assert "没找到「八项原则」的可用正文" in result["text"]
    assert "关键词" not in result["text"]
    assert "贴出来" not in result["text"]
