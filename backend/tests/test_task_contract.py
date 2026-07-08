"""Tests for generalized task contracts.

These tests pin the direction of the current refactor: LengXiaobei
should not learn three demo commands.  It should infer capability
families, require real tool evidence when action is requested, and
mark empty action turns as stalled.
"""

from __future__ import annotations

import asyncio
import time

from backend.core.agent_types import AgentConfig, Phase, RunState
from backend.core.commander import Commander
from backend.core.task_interpreter import infer_task_contract
from backend.tests.helpers import MemoryStub


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


def _make_commander(llm_completer=None) -> Commander:
    return Commander(
        dispatcher=_Dispatcher(),
        memory=MemoryStub(),
        logger=None,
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


def test_local_document_artifacts_require_verification_too():
    for text in (
        "帮我写一份冷小北优化计划文档，保存到桌面",
        "生成一份设计方案，保存成 Markdown 文档",
        "帮我新建一个 txt 文件到桌面",
    ):
        contract = infer_task_contract(text)

        assert contract.kind == "local_work", text
        assert contract.requires_tools is True, text
        assert contract.artifact_expected is True, text
        assert contract.verification_required is True, text
        assert "产物必须落到真实路径" in contract.acceptance_checks, text
        assert "必须读回或检查产物可用" in contract.acceptance_checks, text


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
