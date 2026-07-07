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
from backend.core.code_tasks import format_code_engineer_reply
from backend.core.commander import Commander
from backend.core.intent_router import TaskPlan
from backend.core.local_artifacts import run_remove_recent_artifact
from backend.core.task_contract import assess_task_result, infer_task_contract


class _Memory:
    def add_node(self, **kwargs):
        return {"id": "node"}

    def search(self, *args, **kwargs):
        return []


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


class _ResearchDispatcher:
    def __init__(self):
        self.calls = []

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "web_search":
            query = str(args.get("query") or "")
            if "科技新闻" in query and "AI 人工智能" not in query:
                return {
                    "ok": True,
                    "tool": name,
                    "result": {
                        "ok": True,
                        "results": "1. Tech news today — chip market update | https://example.com/tech",
                    },
                }
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "results": "1. TechCrunch AI — latest stories | https://techcrunch.com/category/artificial-intelligence/",
                },
            }
        if name == "browser_fetch_text":
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "content": "TechCrunch AI: New model release and agent tooling updates.",
                },
            }
        return {"ok": True, "tool": name, "args": args}


class _CodeEngineerDispatcher:
    def __init__(self, *, ok=True, files_changed=None, error=""):
        self.calls = []
        self.ok = ok
        self.files_changed = files_changed if files_changed is not None else ["frontend/src/pages/ChatPage.tsx"]
        self.error = error

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        assert name == "code_engineer"
        if not self.ok:
            return {
                "ok": False,
                "tool": name,
                "result": {
                    "ok": False,
                    "files_changed": self.files_changed,
                    "error": self.error or "code_engineer produced no edit/write file changes",
                    "summary": "Verification passed, but no real source files were changed.",
                },
            }
        return {
            "ok": True,
            "tool": name,
            "result": {
                "ok": True,
                "files_changed": self.files_changed,
                "summary": "Task completed in 1 iteration(s)",
                "verification": {
                    "ok": True,
                    "checks": [
                        {
                            "name": "project_check",
                            "result": {
                                "ok": True,
                                "returncode": 0,
                                "stdout": "✓ 1614 modules transformed\n✓ built in 650ms\n",
                                "stderr": "",
                            },
                        },
                        {
                            "name": "backend_tests",
                            "result": {
                                "ok": True,
                                "returncode": 0,
                                "stdout": "23 passed in 0.10s\n",
                                "stderr": "",
                            },
                        },
                    ],
                },
            },
        }


def _make_commander(llm_completer=None) -> Commander:
    return Commander(
        dispatcher=_Dispatcher(),
        memory=_Memory(),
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


def test_planner_routes_chat_ui_improvement_to_code_engineer_task():
    cmd = _make_commander()

    plan = cmd._plan("优化聊天 UI，让任务结果更容易看懂")

    assert plan.intent == "code_engineer_task"
    assert plan.tool == "code_engineer"
    assert len(plan.args["target_files"]) <= 6
    assert "frontend/src/components/Chat/MessageList.tsx" in plan.args["target_files"]
    assert "backend/core/task_run.py" in plan.args["target_files"]
    assert "backend/core/task_feedback.py" in plan.args["target_files"]
    assert "backend/core/prompting.py" not in plan.args["target_files"]
    assert "用户原话" in plan.args["task"]


def test_planner_routes_work_partner_reply_calibration_to_backend_reply_sources():
    cmd = _make_commander()

    plan = cmd._plan("把冷小北朝着工作搭子的方向更改，回复不要那么弱智")

    assert plan.intent == "code_engineer_task"
    assert "backend/core/commander.py" in plan.args["target_files"]
    assert "backend/core/response_formatting.py" in plan.args["target_files"]
    assert "backend/core/prompting.py" in plan.args["target_files"]
    assert "backend/core/static_intents.py" not in plan.args["target_files"]
    assert "不要塞进正文" in plan.args["task"]


def test_planner_routes_static_intent_cleanup_to_source_files():
    cmd = _make_commander()

    plan = cmd._plan("所以进行静态意图清理工作")

    assert plan.intent == "code_engineer_task"
    assert "backend/core/static_intents.py" in plan.args["target_files"]
    assert "backend/core/deterministic_replies.py" in plan.args["target_files"]
    assert "backend/core/intent_router.py" in plan.args["target_files"]
    assert "backend/core/task_contract.py" in plan.args["target_files"]


def test_architecture_opinion_about_static_intents_stays_chat():
    cmd = _make_commander()
    text = "智能体的设计上我感觉静态意图是最大的问题，模型已经考虑清楚很多东西了"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert plan.intent == "chat"


def test_project_complaint_without_action_stays_chat():
    cmd = _make_commander()
    text = "main 项目之前都不能用，明白吗"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert plan.intent == "chat"


def test_agent_expectation_feedback_stays_chat():
    cmd = _make_commander()
    samples = (
        "我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力",
        "让你处理项目膨胀，结果你越修越大",
        "别打补丁了有问题找源头",
        "因为在还债，一直搞小补丁，程序本身有问题，你打小补丁有啥用",
        "我感觉与其你在这里乱改，不如实际去使用下，这个才是找问题，解决问题，在验证",
    )
    for text in samples:
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert "agent_expectation_feedback" in contract.capabilities, text
        assert plan.intent == "chat", text


def test_emotional_frustration_stays_plain_chat():
    cmd = _make_commander()
    for text in ("我很无语，你知道吗", "我很烦", "真的服了"):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert "emotional_frustration" in contract.capabilities, text
        assert plan.intent == "chat", text


def test_reply_packaging_complaint_stays_chat():
    cmd = _make_commander()
    samples = (
        "普通的聊天都要证据是不是有点离谱了",
        "你把原文收起来做什么",
    )
    for text in samples:
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert "reply_packaging_complaint" in contract.capabilities, text
        assert plan.intent == "chat", text


def test_self_design_opinion_stays_plain_chat():
    cmd = _make_commander()
    text = "你感觉你被设计的合理吗"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "chat"
    assert contract.requires_tools is False
    assert "self_design_opinion" in contract.capabilities
    assert plan.intent == "chat"


def test_reply_review_with_look_verb_stays_analysis():
    cmd = _make_commander()
    for text in (
        "你看看你这回复正常吗",
        "你看下你刚才回复的问题",
        "看看你这回复哪里不对",
    ):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert plan.intent == "chat", text


def test_reply_source_location_still_routes_to_work():
    cmd = _make_commander()
    text = "找一个导致回复僵硬的源头文件"

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert plan.intent == "general_task"


def test_planner_understands_pronoun_followup_for_current_ui():
    cmd = _make_commander()

    plan = cmd._plan("我让你优化他")

    assert plan.intent == "code_engineer_task"
    assert "frontend/src/pages/ChatPage.tsx" in plan.args["target_files"]


def test_planner_keeps_generic_action_as_general_task_not_chat():
    cmd = _make_commander()

    plan = cmd._plan("继续改造吧")

    assert plan.intent == "general_task"
    assert plan.args["kind"] == "local_work"
    assert plan.args["objective"] == "继续改造吧"


def test_reply_rigidity_source_request_is_code_work():
    cmd = _make_commander()
    text = "别把问题推回给我。你现在直接去找导致回复僵硬的源头，找一个最可能的文件名。"
    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "code_work"
    assert "code_work" in contract.capabilities
    assert "code_search" in contract.preferred_tools
    assert plan.intent == "general_task"
    assert plan.args["kind"] == "code_work"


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


def test_split_small_prompt_routes_to_recovery_task():
    cmd = _make_commander()

    plan = cmd._plan(_split_small_prompt())

    assert plan.intent == "split_small_task"
    assert plan.args["original_objective"] == "修复 backend/core/commander.py 里的工具调用问题"
    assert plan.args["previous_status"] == "卡住了"
    assert plan.args["failures"] == ["code_engineer: no changes"]
    assert plan.args["target_files"] == [
        "backend/core/commander.py",
        "frontend/src/pages/ChatPage.tsx",
    ]
    assert plan.args["kind"] == "code_work"


def test_split_small_task_reply_is_compacted_with_recovery_wording():
    dispatcher = _CodeEngineerDispatcher(files_changed=["backend/core/commander.py"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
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


def _verify_prompt() -> str:
    return """补一次检查，确认上一次处理真的可用。

原目标：修复 backend/core/commander.py 里的工具调用问题
上一轮状态：已执行，待检查
相关文件/产物：backend/core/commander.py
已有命令：python3 scripts/check_python_syntax.py backend

要求：
- 必须实际运行检查命令或文件存在性检查。
- 只汇报检查结果，不要写长报告。
- 如果无法检查，直接说缺少什么。"""


def test_verify_prompt_routes_to_verify_previous_task():
    cmd = _make_commander()

    plan = cmd._plan(_verify_prompt())

    assert plan.intent == "verify_previous_task"
    assert plan.args["original_objective"] == "修复 backend/core/commander.py 里的工具调用问题"
    assert plan.args["previous_status"] == "已执行，待检查"
    assert plan.args["related_files"] == ["backend/core/commander.py"]
    assert plan.args["previous_commands"] == ["python3 scripts/check_python_syntax.py backend"]
    assert plan.args["target_files"] == ["backend/core/commander.py"]
    assert plan.args["kind"] == "code_work"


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


def test_pasted_dialogue_about_news_does_not_trigger_fast_research():
    cmd = _make_commander()
    text = """看看这段对话哪里不对：
用户：帮我查今天 AI 资讯
助手：我查了一轮，先给你整理 4 条，来源放在证据里
"""

    contract = infer_task_contract(text)
    plan = cmd._plan(text)

    assert contract.kind == "analysis"
    assert contract.requires_tools is False
    assert "analyze_provided_context" in contract.capabilities
    assert plan.intent == "chat"


def test_current_news_requires_tool_backed_research():
    contract = infer_task_contract("查一下今天最新 AI 资讯")

    assert contract.kind == "research"
    assert contract.requires_tools is True
    assert contract.verification_required is True
    assert "web_search" in contract.preferred_tools
    assert "至少完成一次真实搜索或抓取" in contract.acceptance_checks
    assert "回答中说明来源或搜索结果依据" not in contract.acceptance_checks
    assert all("来源" not in item for item in contract.acceptance_checks)


def test_temporal_small_talk_does_not_become_research():
    cmd = _make_commander()
    for text in ("今天怎么样", "最近怎么样", "你今天怎么样", "今天状态怎么样"):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "chat", text
        assert contract.requires_tools is False, text
        assert plan.intent == "chat", text


def test_weather_requires_tool_lookup_without_news_research():
    cmd = _make_commander()
    contract = infer_task_contract("今天北京天气怎么样")
    plan = cmd._plan("今天北京天气怎么样")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert "weather_lookup" in contract.capabilities
    assert "shell_readonly" in contract.preferred_tools
    assert plan.intent == "general_task"
    assert plan.args["kind"] == "local_work"


def test_fast_research_needs_news_topic_not_bare_today():
    cmd = _make_commander()

    assert cmd._plan("查一下今天最新 AI 资讯").intent == "fast_research"
    assert cmd._plan("今日热点帮我挑 5 条").intent == "fast_research"
    assert cmd._plan("看看今天怎么样").intent == "chat"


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


def test_frontend_verification_does_not_require_file_change():
    cmd = _make_commander()
    for text in ("你去做下前端验证吧", "那个会话在查后端，你去看看前端吧"):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "code_work", text
        assert contract.requires_tools is True, text
        assert contract.artifact_expected is False, text
        assert contract.verification_required is True, text
        assert "代码修改必须产生真实源码文件变更" not in contract.acceptance_checks, text
        assert "运行匹配的项目检查或测试" in contract.acceptance_checks, text
        assert "修改前定位相关文件" not in contract.acceptance_checks, text
        assert plan.intent == "project_check", text
        assert plan.args["mode"] == "frontend", text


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


def test_backend_verification_does_not_require_file_change():
    cmd = _make_commander()
    for text in (
        "你去做下后端验证吧",
        "检查后端",
        "看看后端现在有没有问题",
        "那个会话在查前端，你去看看后端吧",
    ):
        contract = infer_task_contract(text)
        plan = cmd._plan(text)

        assert contract.kind == "code_work", text
        assert contract.requires_tools is True, text
        assert contract.artifact_expected is False, text
        assert contract.verification_required is True, text
        assert "代码修改必须产生真实源码文件变更" not in contract.acceptance_checks, text
        assert "运行匹配的项目检查或测试" in contract.acceptance_checks, text
        assert plan.intent == "project_check", text
        assert plan.args["mode"] == "backend", text


def test_reading_local_document_does_not_expect_new_artifact():
    contract = infer_task_contract("看下桌面上的文档")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is False
    assert contract.verification_required is False

    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "filesystem_read",
                "args": {"path": "/Users/panhao/Desktop/a.md"},
                "result": {"ok": True, "content": "hello"},
            },
        ],
        "读完了",
    )

    assert assessment.status == "completed"
    assert assessment.productive is True
    assert assessment.evidence.files_read == ["/Users/panhao/Desktop/a.md"]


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


def test_simple_file_save_does_not_require_extra_verification():
    contract = infer_task_contract("把这个保存成文件")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is True
    assert contract.verification_required is False

    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "filesystem_write",
                "args": {"path": "/tmp/lengxiaobei-note.txt"},
                "result": {"ok": True, "path": "/tmp/lengxiaobei-note.txt"},
            },
        ],
        "保存好了",
    )

    assert assessment.status == "completed"
    assert assessment.productive is True
    assert assessment.evidence.artifacts == ["/tmp/lengxiaobei-note.txt"]


def test_assessment_marks_action_without_tools_as_stalled():
    contract = infer_task_contract("帮我做一个番茄钟网页工具")
    assessment = assess_task_result(contract, [], "可以，我来做")

    assert assessment.status == "stalled"
    assert assessment.productive is False
    assert "no tool" in assessment.reason


def test_assessment_marks_plain_repetition_blocker_as_blocked():
    contract = infer_task_contract("查一下今天最新 AI 资讯")
    assessment = assess_task_result(
        contract,
        [{"tool": "web_search", "args": {"query": "AI 最新资讯"}, "result": {"ok": True}}],
        "这轮卡在重复动作上，已经停止继续重复。",
    )

    assert assessment.status == "blocked"
    assert assessment.productive is False


def test_assessment_accepts_artifact_with_verification():
    contract = infer_task_contract("帮我做一个番茄钟网页工具")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "filesystem_write",
                "args": {"path": "~/Desktop/番茄钟/index.html"},
                "result": {"ok": True, "path": "~/Desktop/番茄钟/index.html"},
            },
            {
                "tool": "shell_readonly",
                "args": {"command": "python3 scripts/check_python_syntax.py backend"},
                "result": {"returncode": 0, "stdout": "", "stderr": ""},
            },
        ],
        "做好了",
    )

    assert assessment.status == "completed"
    assert assessment.productive is True
    assert "~/Desktop/番茄钟/index.html" in assessment.evidence.artifacts
    assert assessment.evidence.verification


def test_assessment_rejects_code_mutation_without_file_change():
    contract = infer_task_contract("帮我修复 ChatPage 的按钮样式")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "code_search",
                "args": {"pattern": "ChatPage"},
                "result": {"ok": True, "matches": []},
            },
            {
                "tool": "shell_exec",
                "args": {"command": "npm run check"},
                "result": {"returncode": 0, "stdout": "ok", "stderr": ""},
            },
        ],
        "检查通过",
    )

    assert assessment.status == "incomplete"
    assert assessment.productive is True
    assert "no created/changed file" in assessment.reason


def test_assessment_treats_repeated_tool_loop_reply_as_blocked():
    contract = infer_task_contract("查一下今天最新 AI 资讯")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "web_search",
                "args": {"query": "2026 AI 最新资讯"},
                "result": {"ok": True, "results": "1. example | https://example.com"},
            }
        ],
        "工具调用陷入重复：工具 web_fetch 已被调用 4 次，请换一种方法或直接给出答案。",
    )

    assert assessment.status == "blocked"
    assert assessment.productive is False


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


def test_code_engineer_reply_does_not_push_processing_record_by_default():
    reply = format_code_engineer_reply({
        "ok": True,
        "files_changed": ["backend/core/prompting.py"],
        "verification": {"ok": True, "checks": [{"command": "pytest -q", "ok": True}]},
    })

    assert reply.startswith("改好了。")
    assert "backend/core/prompting.py" in reply
    assert "检查：" in reply
    assert "处理记录" not in reply


def test_recent_artifact_delete_failure_lists_problem_without_processing_record():
    async def fake_delete(name, args):
        assert name == "filesystem_delete"
        return {"ok": False, "deleted": False}

    reply, tool_calls, _observations = asyncio.run(run_remove_recent_artifact(
        {
            "title": "旧页面",
            "path": "/tmp/old-page/index.html",
            "delete_targets": ["/tmp/old-page/index.html"],
        },
        execute_tool=fake_delete,
        unwrap_tool_payload=lambda value: value,
    ))

    assert len(tool_calls) == 1
    assert "没有完全删干净" in reply
    assert "/tmp/old-page/index.html" in reply
    assert "处理记录" not in reply


def test_research_loop_continues_when_model_offers_next_tool_instead_of_using_it():
    responses = iter([
        '<tool name="web_search">\n{"query": "AI 最新资讯"}\n</tool>',
        "我抓到搜索结果了。要不要我用 browser_fetch_text 接着抓具体标题？",
        '<tool name="browser_fetch_text">\n{"url": "https://techcrunch.com/category/artificial-intelligence/"}\n</tool>',
        "我查到了 TechCrunch AI 的最新动态：New model release and agent tooling updates.",
    ])

    async def fake_llm(prompt="", system="", history=None):
        return next(responses)

    dispatcher = _ResearchDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-research-deferred-tool"),
        tools={},
        llm_completer=fake_llm,
        config=AgentConfig(max_tool_rounds=5),
    )
    state = RunState(phase=Phase.DIAGNOSE)
    contract = infer_task_contract("查一下今天最新 AI 资讯")

    reply, tool_calls, iterations, _run_id, observations = asyncio.run(
        cmd._run_llm_loop_inner(
            "查一下今天最新 AI 资讯",
            [],
            "",
            state,
            time.time(),
            task_contract=contract,
        )
    )

    assert "要不要我" not in reply
    assert "我查到了" in reply
    assert [name for name, _args in dispatcher.calls] == ["web_search", "browser_fetch_text"]
    assert [call["name"] for call in tool_calls] == ["web_search", "browser_fetch_text"]
    assert iterations == 4
    assert len(observations) == 2


def test_microtask_preview_counts_as_artifact_and_verification():
    contract = infer_task_contract("帮我做一个番茄钟网页工具")

    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "microtask_create",
                "args": {"target_file": "frontend/public/autonomy-demo/pomodoro.html"},
                "result": {"ok": True, "task_id": "t1"},
            },
            {
                "tool": "microtask_run",
                "args": {"task_id": "t1"},
                "result": {"ok": True, "action": "passed", "test_status": "passed"},
            },
            {
                "tool": "microtask_preview",
                "args": {"task_id": "t1"},
                "result": {
                    "ok": True,
                    "path": "frontend/public/autonomy-demo/pomodoro.html",
                    "preview_kind": "html",
                },
            },
        ],
        "我已经做出一版，并放进待审核闭环了。",
    )

    assert assessment.status == "completed"
    assert "frontend/public/autonomy-demo/pomodoro.html" in assessment.evidence.artifacts
    assert assessment.evidence.verification


def test_project_refactor_request_routes_to_code_engineer_not_demo_artifact():
    cmd = _make_commander()

    plan = cmd._plan("帮我改造项目里的前端工具页面")

    assert plan.intent == "code_engineer_task"
    assert plan.tool == "code_engineer"
    assert plan.args["task"] == "帮我改造项目里的前端工具页面"
    assert plan.args["max_iterations"] == 2


def test_code_engineer_task_runs_once_and_reports_changed_files():
    dispatcher = _CodeEngineerDispatcher(files_changed=["frontend/src/pages/ChatPage.tsx"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-code-engineer-task"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我修改 frontend/src/pages/ChatPage.tsx，修复按钮文案"))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["code_engineer"]
    assert dispatcher.calls[0][1]["target_files"] == ["frontend/src/pages/ChatPage.tsx"]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["artifacts"] == ["frontend/src/pages/ChatPage.tsx"]
    assert result["task_assessment"]["evidence"]["verification"] == ["code_engineer completed"]
    assert "改好了。" in result["text"]
    assert "frontend/src/pages/ChatPage.tsx" in result["text"]


def test_code_engineer_task_blocks_when_no_real_code_change():
    dispatcher = _CodeEngineerDispatcher(ok=False, files_changed=[])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-code-engineer-no-change"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("修复 backend/core/commander.py 里的工具调用问题"))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_assessment"]["evidence"]["artifacts"] == []
    assert result["task_assessment"]["evidence"]["failures"]
    assert "没改成" in result["text"]
    assert "没有产生真实源码改动" in result["text"]
    assert "code_engineer produced" not in result["text"]
    assert "no edit/write" not in result["text"]
