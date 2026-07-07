"""Tests for generalized task contracts.

These tests pin the direction of the current refactor: LengXiaobei
should not learn three demo commands.  It should infer capability
families, require real tool evidence when action is requested, and
mark empty action turns as stalled.
"""

from __future__ import annotations

import asyncio
import logging
import time

from backend.core.agent_types import AgentConfig, Phase, RunState
from backend.core.execution_kinds import USER_PROGRESS_LABELS_BY_PLAN_INTENT
from backend.core import task_feedback
from backend.core.commander import Commander
from backend.core.intent_router import TaskPlan
from backend.core.task_contract import infer_task_contract
from backend.tests.helpers import CodeEngineerDispatcherStub, MemoryStub


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


def _make_commander(llm_completer=None) -> Commander:
    return Commander(
        dispatcher=_Dispatcher(),
        memory=MemoryStub(),
        logger=logging.getLogger("test-task-contract"),
        tools={},
        llm_completer=llm_completer,
        config=AgentConfig(max_tool_rounds=4),
    )


def test_chat_ui_improvement_is_code_work_not_plain_chat():
    contract = infer_task_contract("优化聊天 UI，让任务结果更容易看懂")

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is True
    assert contract.verification_required is True
    assert "代码修改必须产生真实源码文件变更" in contract.acceptance_checks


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

    result = asyncio.run(cmd.handle_message("继续改造吧"))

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

    result = asyncio.run(cmd.handle_message("继续改造吧，带上执行记录"))

    assert result["plan"]["intent"] == "general_task"
    assert "执行细节：" in result["text"]
    assert "运行：pwd" in result["text"]


def test_task_progress_labels_keep_explicit_user_facing_boundary():
    assert set(USER_PROGRESS_LABELS_BY_PLAN_INTENT) == {
        "browser_action",
        "fast_research",
        "local_html_artifact",
        "local_markdown_artifact",
        "open_recent_artifact",
        "install_recent_artifact",
        "remove_recent_artifact",
        "git_status",
        "project_check",
        "code_engineer_task",
        "local_doc_lookup",
        "local_file_read",
        "direct_shell",
    }
    labels = task_feedback.task_progress_labels(TaskPlan(
        "general_task",
        None,
        {"kind": "code_work"},
        "用户请求需要工具执行",
    ))

    assert labels["planned"] == "准备动手"
    assert labels["executing"] == "正在修改代码"
    assert labels["verifying"] == "正在检查结果"


def test_general_task_preserves_substantive_answer_after_tools():
    calls = {"count": 0}

    async def fake_llm(prompt: str = "", system: str = "", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return '<tool name="shell_readonly">\n{"command": "pwd"}\n</tool>'
        return "最可能的源头文件是 backend/core/prompting.py。下一步应该先把普通聊天从执行阶段提示里拆出来。"

    cmd = _make_commander(llm_completer=fake_llm)

    result = asyncio.run(cmd.handle_message("找一个导致回复僵硬的源头文件"))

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

    result = asyncio.run(cmd.handle_message("找一个导致回复僵硬的源头文件，带上处理记录"))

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

    result = asyncio.run(cmd.handle_message("找一下冷小北回复僵硬最可能的源码入口，只要给一个文件名和一句理由。"))

    assert result["plan"]["intent"] == "general_task"
    assert "最可能的源头文件是 `backend/core/prompting.py`" in result["text"]
    assert "负责构造普通聊天" in result["text"]
    assert "工具循环" in result["text"]
    assert "任务收尾" in result["text"]
    assert "本轮读取过这个文件" not in result["text"]
    assert "执行细节：" not in result["text"]
    assert "## 执行日志" not in result["text"]


def _split_small_prompt() -> str:
    return """把上一次处理拆成一个最小可验证动作，然后只执行第一步。

原目标：修复 backend/core/commander.py 里的工具调用问题
上一轮状态：卡住了
失败点：code_engineer: no changes
已有改动/相关文件：backend/core/commander.py；frontend/src/pages/ChatPage.tsx
已有检查：pytest backend/tests/test_task_contract.py -q
原验收条件：
- 代码修改必须产生真实源码文件变更

要求：
- 不要写长报告。
- 只选一个最小动作执行。
- 必须实际执行，并在结果里简短说明查了什么、改了什么或跑了什么。
- 如果还是不能执行，直接说阻塞点。"""


def test_split_small_task_reply_is_compacted_with_recovery_wording():
    dispatcher = CodeEngineerDispatcherStub(files_changed=["backend/core/commander.py"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-split-small-code-engineer"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(_split_small_prompt()))

    assert result["plan"]["intent"] == "split_small_task"
    assert [name for name, _args in dispatcher.calls] == ["code_engineer"]
    assert dispatcher.calls[0][1]["target_files"] == [
        "backend/core/commander.py",
        "frontend/src/pages/ChatPage.tsx",
    ]
    assert dispatcher.calls[0][1]["max_iterations"] == 1
    assert "只做一个最小源码改动" in dispatcher.calls[0][1]["task"]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["files_changed"] == ["backend/core/commander.py"]
    assert result["task_assessment"]["evidence"]["verification"] == ["code_engineer completed"]
    assert "已拆小执行：修复 backend/core/commander.py 里的工具调用问题" in result["text"]
    assert "处理文件：backend/core/commander.py" in result["text"]
    assert "检查：code_engineer completed" in result["text"]


def test_artifact_requests_map_to_general_code_work_not_a_demo_command():
    snake = infer_task_contract("给我做一个贪吃蛇小游戏，放到桌面")
    timer = infer_task_contract("帮我做一个番茄钟网页工具，保存到桌面")

    assert snake.kind == "code_work"
    assert timer.kind == "code_work"
    assert snake.artifact_expected is True
    assert timer.artifact_expected is True
    assert snake.verification_required is True
    assert timer.verification_required is True
    assert "code_work" in snake.capabilities
    assert "code_work" in timer.capabilities
    assert "贪吃蛇" not in " ".join(snake.preferred_tools)


def test_pasted_data_analysis_does_not_force_tools():
    text = """帮我看下这个报错:

Traceback (most recent call last):
  File "app.py", line 1, in <module>
    boom()
ValueError: broken
"""
    contract = infer_task_contract(text)

    assert contract.kind == "analysis"
    assert contract.requires_tools is False
    assert contract.capabilities == ["analyze_provided_context"]


def test_current_news_requires_tool_backed_research():
    contract = infer_task_contract("查一下今天最新 AI 资讯")

    assert contract.kind == "research"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert "web_search" in contract.preferred_tools
    assert "至少完成一次真实搜索或抓取" in contract.acceptance_checks
    assert "回答中说明来源或搜索结果依据" not in contract.acceptance_checks
    assert all("来源" not in item for item in contract.acceptance_checks)


def test_code_mutation_requires_real_file_change():
    contract = infer_task_contract("帮我修复 ChatPage 的按钮样式")

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is True
    assert contract.verification_required is True
    assert "代码修改必须产生真实源码文件变更" in contract.acceptance_checks


def test_project_check_does_not_require_file_change():
    contract = infer_task_contract("检查项目")

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is False
    assert contract.verification_required is True
    assert "运行匹配的项目检查或测试" in contract.acceptance_checks
    assert "修改前定位相关文件" not in contract.acceptance_checks


def test_git_status_commit_advice_is_local_readonly_work():
    for text in (
        "看下 git 状态",
        "现在代码状态怎么样",
        "代码是否需要提交一次",
        "提交当前改动",
    ):
        contract = infer_task_contract(text)

        assert contract.kind == "local_work", text
        assert contract.capabilities == ["git_status"], text
        assert contract.requires_tools is True, text
        assert contract.artifact_expected is False, text
        assert contract.verification_required is False, text
        assert contract.preferred_tools == ["shell_readonly"], text
        assert "读取真实 git status/diff 后回答" in contract.acceptance_checks, text
        assert "不自动提交未确认改动" in contract.acceptance_checks, text


def test_reading_explicit_code_file_is_local_work_not_code_mutation():
    contract = infer_task_contract("看下 backend/core/commander.py")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is False
    assert contract.verification_required is False
    assert "filesystem_read" in contract.preferred_tools


def test_mutating_explicit_code_file_still_requires_change_and_verification():
    contract = infer_task_contract("修复 backend/core/commander.py 里的工具调用问题")

    assert contract.kind == "code_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is True
    assert contract.verification_required is True
    assert "代码修改必须产生真实源码文件变更" in contract.acceptance_checks


def test_commander_reprompts_then_stalls_when_action_turn_never_uses_tools():
    calls = {"count": 0}

    async def fake_llm(prompt: str, system: str = "", history=None):
        calls["count"] += 1
        return "好的，我可以帮你做一个番茄钟网页。"

    cmd = _make_commander(llm_completer=fake_llm)
    state = RunState(phase=Phase.DIAGNOSE)
    contract = infer_task_contract("帮我做一个番茄钟网页工具")

    reply, tool_calls, iterations, _run_id, observations = asyncio.run(
        cmd._run_llm_loop_inner(
            "帮我做一个番茄钟网页工具",
            [],
            "",
            state,
            time.time(),
            task_contract=contract,
        )
    )

    assert calls["count"] == 2
    assert iterations == 2
    assert tool_calls == []
    assert observations == []
    assert "没有真正执行" in reply
    assert "下一步" in reply
    assert "没有真正动手" not in reply
    assert "stalled" not in reply
    assert "任务类型" not in reply
    assert "模型原始回复" not in reply

