from __future__ import annotations

import asyncio
import logging

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.tests.helpers import MemoryStub


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


def _make_commander(llm_completer=None) -> Commander:
    return Commander(
        dispatcher=_Dispatcher(),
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

    result = asyncio.run(cmd.handle_message("继续改造吧", include_debug=True))

    assert result["plan"]["intent"] == "general_task"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["commands_run"] == ["pwd"]
    assert "已完成一次定位：继续改造吧" in result["text"]
    assert "实际动作：" in result["text"]
    assert "执行细节：" not in result["text"]
    assert "运行了 1 项本地命令" in result["text"]
    assert "运行：pwd" not in result["text"]
    assert "处理完了：" not in result["text"]
    assert "## 执行日志" not in result["text"]
    assert "内部过程说明" not in result["text"]


def test_general_task_reply_keeps_raw_commands_only_when_record_requested():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return '<tool name="shell_readonly">\n{"command": "pwd"}\n</tool>'
        return "## 执行日志\n\n内部过程说明。"

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("继续改造吧，带上执行记录", include_debug=True))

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
