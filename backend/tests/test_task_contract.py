"""Tests for generalized task contracts.

These tests pin the direction of the current refactor: LengXiaobei
should not learn three demo commands.  It should infer capability
families, require real tool evidence when action is requested, and
mark empty action turns as stalled.
"""

from __future__ import annotations

import asyncio
from datetime import date
import logging
import time

from backend.core.agent_types import AgentConfig, Phase, RunState
from backend.core.execution_kinds import USER_PROGRESS_LABELS_BY_PLAN_INTENT
from backend.core import task_feedback
from backend.core.code_tasks import format_code_engineer_reply
from backend.core.commander import Commander
from backend.core.fast_research import (
    extract_feed_items,
    format_fast_news_reply,
    news_impact_line,
    select_diverse_feed_items,
)
from backend.core.intent_router import TaskPlan
from backend.core.local_artifacts import run_remove_recent_artifact
from backend.core.stream_events import reset_event_sink, set_event_sink
from backend.core.task_contract import assess_task_result, infer_task_contract


class _Memory:
    def add_node(self, **kwargs):
        return {"id": "node"}

    def search(self, *args, **kwargs):
        return []


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


class _ShellDispatcher:
    async def dispatch(self, name, args):
        assert name == "shell_readonly"
        assert args["command"] == "python3 --version"
        return {
            "ok": True,
            "tool": name,
            "result": {
                "returncode": 0,
                "stdout": "Python 3.12.0\n",
                "stderr": "",
            },
            "elapsed_ms": 1.0,
        }


class _ProjectCheckDispatcher:
    def __init__(self, fail_backend=False):
        self.calls = []
        self.fail_backend = fail_backend

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        assert name == "shell_exec"
        command = args["command"]
        if "pytest" in command and self.fail_backend:
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "returncode": 1,
                    "stdout": "1 failed, 467 passed in 12.34s\n",
                    "stderr": "",
                },
            }
        if "pytest" in command:
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "returncode": 0,
                    "stdout": "468 passed, 1 skipped, 8 warnings in 11.36s\n",
                    "stderr": "",
                },
            }
        return {
            "ok": True,
            "tool": name,
            "result": {
                "returncode": 0,
                "stdout": "✓ 1613 modules transformed\n✓ built in 680ms\n",
                "stderr": "",
            },
        }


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


class _FastResearchDispatcher:
    def __init__(self):
        self.calls = []

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "web_fetch":
            url = args["url"]
            xml_url = url.replace("&", "&amp;")
            title = "Venice AI becomes a unicorn"
            if "theverge" in url:
                title = "Some of the nation's rich are letting AI teach their kids"
            elif "techcrunch" in url:
                title = "AI startup raises new funding"
            return {
                "ok": True,
                "tool": name,
                "result": f"""<?xml version="1.0"?>
<rss><channel>
<item>
  <title>{title}</title>
  <link>{xml_url}/story</link>
  <pubDate>Mon, 06 Jul 2026 08:00:00 GMT</pubDate>
  <description>Fresh AI news summary from {xml_url}</description>
</item>
<item>
  <title>Microsoft lays off 4,800 employees</title>
  <link>{xml_url}/layoffs</link>
  <pubDate>Mon, 06 Jul 2026 09:00:00 GMT</pubDate>
  <description>Company workforce update with no specific product news.</description>
</item>
</channel></rss>""",
            }
        if name == "web_search":
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "results": "\n".join([
                        "1. OpenAI releases new agent browser — new AI agent workflow | https://example.com/openai-agent",
                        "2. Anthropic updates Claude Code — coding agent gets enterprise controls | https://example.com/claude-code",
                        "3. 每日AI资讯 - 猫目 | https://example.com/ai-daily",
                    ]),
                },
            }
        return {"ok": True, "tool": name, "args": args}


class _BrowserDispatcher:
    def __init__(self, *, ok=True):
        self.calls = []
        self.ok = ok

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        if not self.ok:
            return {
                "ok": False,
                "tool": name,
                "result": {"ok": False, "error": "browser unavailable"},
            }
        if name == "browser_search":
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "query": args["query"],
                    "url": f"https://www.google.com/search?q={args['query']}",
                    "opened": True,
                },
            }
        if name == "browser_open":
            return {
                "ok": True,
                "tool": name,
                "result": {"ok": True, "url": args["url"], "opened": True},
            }
        return {"ok": True, "tool": name, "args": args}


class _ArtifactDispatcher:
    def __init__(self, screenshot_ok=True):
        self.calls = []
        self.files = {}
        self.screenshot_ok = screenshot_ok

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "filesystem_write":
            self.files[args["path"]] = args["content"]
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "path": args["path"],
                    "bytes": len(args["content"].encode("utf-8")),
                },
            }
        if name == "filesystem_delete":
            self.files.pop(args["path"], None)
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "path": args["path"],
                    "deleted": True,
                },
            }
        if name == "shell_readonly":
            assert "read_text" in args["command"] or args["command"].startswith("test ")
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "returncode": 0,
                    "stdout": "ok: /tmp/index.html (2048 bytes)\n",
                    "stderr": "",
                },
            }
        if name == "browser_screenshot":
            assert args["url"].startswith("file://")
            assert args["path"].endswith("preview.png")
            if not self.screenshot_ok:
                return {
                    "ok": False,
                    "tool": name,
                    "result": {"ok": False, "error": "playwright unavailable"},
                }
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "url": args["url"],
                    "path": args["path"],
                },
            }
        if name == "shell_exec":
            assert args["command"].startswith(("open ", "chmod +x "))
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "returncode": 0,
                    "stdout": "",
                    "stderr": "",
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
    assert "这轮已经动手，但还没形成可用结论：继续改造吧" in result["text"]
    assert "做过的事：" in result["text"]
    assert "执行细节：" not in result["text"]
    assert "运行：pwd" in result["text"]
    assert "处理完了：" not in result["text"]
    assert "## 执行日志" not in result["text"]
    assert "内部过程说明" not in result["text"]


def test_task_progress_labels_keep_explicit_user_facing_boundary():
    assert set(USER_PROGRESS_LABELS_BY_PLAN_INTENT) == {
        "browser_action",
        "fast_research",
        "local_html_artifact",
        "local_markdown_artifact",
        "open_recent_artifact",
        "install_recent_artifact",
        "remove_recent_artifact",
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

    assert labels["planned"] == "已识别任务"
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
    assert "本轮读取过这个文件" in result["text"]
    assert "执行细节：" not in result["text"]
    assert "## 执行日志" not in result["text"]


def _split_small_prompt() -> str:
    return """把上一轮任务拆成一个最小可验证动作，然后只执行第一步。

原目标：修复 backend/core/commander.py 里的工具调用问题
上一轮状态：这轮卡住了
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
    assert plan.args["previous_status"] == "这轮卡住了"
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
    return """补一次检查，确认上一轮任务真的可用。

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


def test_verify_previous_code_task_runs_project_check_and_compacts_reply():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-verify-previous-code-task"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(_verify_prompt()))

    assert result["plan"]["intent"] == "verify_previous_task"
    assert [name for name, _args in dispatcher.calls] == ["shell_exec"]
    assert "pytest backend/tests" in dispatcher.calls[0][1]["command"]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["commands_run"] == [
        dispatcher.calls[0][1]["command"]
    ]
    assert result["task_assessment"]["evidence"]["verification"] == [
        dispatcher.calls[0][1]["command"]
    ]
    assert "检查通过：修复 backend/core/commander.py 里的工具调用问题" in result["text"]
    assert "运行：" in result["text"]


def test_verify_explicit_artifact_runs_file_check_not_project_check():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-verify-explicit-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    prompt = """补一次检查，确认这个本地产物真的可用。

标题：贪吃蛇小游戏
类型：snake
产物路径：/tmp/lxb/snake/index.html

要求：
- 必须实际运行检查命令或文件存在性检查。
- 只汇报检查结果，不要写长报告。"""

    result = asyncio.run(cmd.handle_message(prompt))

    assert result["plan"]["intent"] == "verify_previous_task"
    assert result["plan"]["args"]["artifact_check"] is True
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == ["shell_readonly"]
    assert dispatcher.calls[0][1]["command"] == "test -s /tmp/lxb/snake/index.html"
    assert "检查通过：检查 贪吃蛇小游戏" in result["text"]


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
    assert "没有真正动手" in reply
    assert "下一步" in reply
    assert "stalled" not in reply
    assert "任务类型" not in reply
    assert "模型原始回复" not in reply


def test_direct_shell_command_runs_tool_and_closes_loop():
    cmd = Commander(
        dispatcher=_ShellDispatcher(),
        memory=_Memory(),
        logger=logging.getLogger("test-direct-shell"),
        tools={},
        config=AgentConfig(max_tool_rounds=4),
    )

    result = asyncio.run(cmd.handle_message("运行 python3 --version"))

    assert result["plan"]["intent"] == "direct_shell"
    assert result["tool_calls"][0]["name"] == "shell_readonly"
    assert result["tool_calls"][0]["args"]["command"] == "python3 --version"
    assert result["task_contract"]["kind"] == "local_work"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["commands_run"] == ["python3 --version"]
    assert "Python 3.12.0" in result["text"]
    assert "当前 Python 版本" in result["text"]
    assert "stdout" not in result["text"]


def test_direct_shell_planner_does_not_run_vague_natural_language():
    cmd = _make_commander()

    direct = cmd._plan("执行 ls")
    vague = cmd._plan("运行一下测试")
    backend_check = cmd._plan("运行后端测试")
    frontend_check = cmd._plan("运行前端构建")

    assert direct.intent == "direct_shell"
    assert direct.args["command"] == "ls"
    assert vague.intent == "project_check"
    assert vague.args["mode"] == "backend"
    assert backend_check.intent == "project_check"
    assert backend_check.args["mode"] == "backend"
    assert frontend_check.intent == "project_check"
    assert frontend_check.args["mode"] == "frontend"


def test_explicit_browser_requests_route_to_browser_tools_without_llm_loop():
    cmd = _make_commander()

    search = cmd._plan("打开浏览器搜索 Otoman 的视频")
    open_url = cmd._plan("用浏览器打开 https://example.com/demo")
    research = cmd._plan("查一下今天最新 AI 资讯")

    assert search.intent == "browser_action"
    assert search.tool == "browser_search"
    assert search.args["query"] == "Otoman 的视频"
    assert open_url.intent == "browser_action"
    assert open_url.tool == "browser_open"
    assert open_url.args["url"] == "https://example.com/demo"
    assert research.intent == "fast_research"


def test_explicit_browser_search_runs_tool_and_closes_loop():
    dispatcher = _BrowserDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-browser-action"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("打开浏览器搜索 Otoman 的视频"))

    assert result["plan"]["intent"] == "browser_action"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["browser_search"]
    assert dispatcher.calls[0][1]["query"] == "Otoman 的视频"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["browser_actions"] == ["Otoman 的视频"]
    assert result["task_assessment"]["evidence"]["web_queries"] == [
        "https://www.google.com/search?q=Otoman 的视频"
    ]
    assert "浏览器搜索已执行" in result["text"]
    assert "可以直接打开上面的页面地址" in result["text"]
    assert "处理记录" not in result["text"]


def test_direct_task_emits_user_visible_progress_events():
    dispatcher = _BrowserDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-task-progress-events"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    events = []
    token = set_event_sink(lambda event_type, payload: events.append((event_type, payload)))
    try:
        result = asyncio.run(cmd.handle_message("打开浏览器搜索 Otoman 的视频"))
    finally:
        reset_event_sink(token)

    progress = [payload for event_type, payload in events if event_type == "turn.progress"]
    assert result["task_assessment"]["status"] == "completed"
    assert [item["stage"] for item in progress] == ["planned", "executing", "verifying", "done"]
    assert progress[1]["label"] == "正在操作浏览器"
    assert progress[-1]["label"] == "任务已完成"
    assert progress[-1]["status"] == "completed"


def test_code_engineer_reply_does_not_push_processing_record_by_default():
    reply = format_code_engineer_reply({
        "ok": True,
        "files_changed": ["backend/core/prompting.py"],
        "verification": {"ok": True, "checks": [{"command": "pytest -q", "ok": True}]},
    })

    assert "代码修改完成" in reply
    assert "backend/core/prompting.py" in reply
    assert "验证：" in reply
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


def test_explicit_browser_failure_is_marked_blocked_with_human_reply():
    dispatcher = _BrowserDispatcher(ok=False)
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-browser-action-failure"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("打开浏览器搜索 Otoman 的视频"))

    assert result["plan"]["intent"] == "browser_action"
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_assessment"]["evidence"]["failures"] == ["browser_search: browser unavailable"]
    assert "浏览器搜索没执行成功" in result["text"]
    assert "browser unavailable" in result["text"]


def test_project_check_runs_bounded_verification_without_llm_loop():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-project-check"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("检查项目"))

    assert result["plan"]["intent"] == "project_check"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"
    assert [call["name"] for call in result["tool_calls"]] == ["shell_exec", "shell_exec"]
    assert [args["command"] for _name, args in dispatcher.calls] == [
        "npm run check",
        "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests --disable-warnings",
    ]
    assert result["task_assessment"]["evidence"]["commands_run"] == [
        "npm run check",
        "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests --disable-warnings",
    ]
    assert len(result["task_assessment"]["evidence"]["verification"]) == 2
    assert "2 项检查都通过了" in result["text"]
    assert "可以继续下一步" in result["text"]
    assert "检查记录" not in result["text"]
    assert "下方检查记录" not in result["text"]
    assert "命令：" not in result["text"]
    assert "468 passed" in result["text"]


def test_project_check_surfaces_failed_test_command_as_evidence():
    dispatcher = _ProjectCheckDispatcher(fail_backend=True)
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-project-check-failure"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("跑全量测试"))

    assert result["plan"]["intent"] == "project_check"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["failures"] == ["shell_exec: failed"]
    assert "没通过" in result["text"]
    assert "先按上面的失败摘要处理" in result["text"]
    assert "检查记录" not in result["text"]
    assert "下方检查记录" not in result["text"]
    assert "1 failed" in result["text"]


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


def test_fast_research_ai_news_uses_bounded_feeds_without_llm_loop():
    dispatcher = _FastResearchDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-fast-research"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("查一下今天最新 AI 资讯"))

    assert result["plan"]["intent"] == "fast_research"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"
    assert "挑 5 条值得关注的" in result["text"]
    assert "先按影响排了优先级" in result["text"]
    assert "原文" not in result["text"]
    assert "来源我放在下方" not in result["text"]
    assert "下方证据" not in result["text"]
    assert any(title in result["text"] for title in (
        "Some of the nation's rich are letting AI teach their kids",
        "AI startup raises new funding",
        "Venice AI becomes a unicorn",
    ))
    assert "OpenAI releases new agent browser" in result["text"]
    assert "Anthropic updates Claude Code" in result["text"]
    assert "Microsoft lays off" not in result["text"]
    assert result["text"].count("影响：") == 5
    assert "要不要我" not in result["text"]
    assert [name for name, _args in dispatcher.calls] == [
        "web_fetch", "web_fetch", "web_fetch", "web_search",
    ]
    web_queries = result["task_assessment"]["evidence"]["web_queries"]
    assert len(web_queries) == 4
    assert any("theverge.com" in query for query in web_queries)
    assert any("techcrunch.com" in query for query in web_queries)
    assert any("artificialintelligence-news.com" in query for query in web_queries)
    assert any("AI 人工智能 最新资讯" in query for query in web_queries)
    assert "中文资讯入口" in result["text"]
    assert "Fresh AI news summary" not in result["text"]
    assert "https://" not in result["text"]
    assert len(result["tool_calls"]) == 4


def test_fast_news_reply_backfills_to_five_with_concrete_search_results():
    feed_items = [
        {
            "title": "OpenAI releases a new agent browser",
            "url": "https://example.com/openai-agent",
            "published": "2026-07-07",
            "snippet": "OpenAI AI agent browser workflow for web tasks.",
            "source": "TechCrunch",
        },
        {
            "title": "Anthropic updates Claude Code for enterprise teams",
            "url": "https://example.com/claude-code",
            "published": "2026-07-07",
            "snippet": "Claude Code AI coding agent gets enterprise controls.",
            "source": "The Verge",
        },
        {
            "title": "Nvidia announces new AI infrastructure system",
            "url": "https://example.com/nvidia-ai",
            "published": "2026-07-07",
            "snippet": "AI data center hardware and liquid-cooled infrastructure.",
            "source": "AI News",
        },
    ]
    search_items = [
        {
            "title": "每日AI资讯 - 猫目",
            "url": "https://example.com/ai-daily",
            "snippet": "AI news portal",
        },
        {
            "title": "Google DeepMind ships new Gemini robotics model",
            "url": "https://example.com/gemini-robotics",
            "snippet": "Gemini AI robotics model update.",
        },
        {
            "title": "Mistral launches enterprise AI agent platform",
            "url": "https://example.com/mistral-agent",
            "snippet": "Mistral AI agent platform for enterprise workflow.",
        },
    ]

    reply = format_fast_news_reply(
        "帮我查今天最新的 AI 资讯, 挑 5 条值得关注的, 用普通话讲清楚影响",
        feed_items,
        search_items,
    )

    assert "挑 5 条值得关注的" in reply
    assert "只筛到" not in reply
    assert reply.count("影响：") == 5
    assert "Google DeepMind ships new Gemini robotics model" in reply
    assert "Mistral launches enterprise AI agent platform" in reply
    assert "每日AI资讯 - 猫目" not in "\n".join(reply.splitlines()[0:14])
    assert "先按影响排了优先级" in reply
    assert "原文" not in reply
    assert "来源我放在下方" not in reply
    assert "证据" not in reply


def test_fast_news_reply_relaxes_source_limit_when_feeds_can_fill_five():
    feed_items = [
        {
            "title": f"The Verge AI story {idx}",
            "url": f"https://example.com/verge-{idx}",
            "published": "2026-07-07",
            "snippet": "AI model and product update.",
            "source": "The Verge",
        }
        for idx in range(4)
    ] + [
        {
            "title": "TechCrunch AI security story",
            "url": "https://example.com/tc-security",
            "published": "2026-07-07",
            "snippet": "AI security attack campaign.",
            "source": "TechCrunch",
        }
    ]

    reply = format_fast_news_reply("帮我查今天最新的 AI 资讯", feed_items, [])

    assert "挑 5 条值得关注的" in reply
    assert "只筛到" not in reply
    assert reply.count("影响：") == 5


def test_fast_news_reply_does_not_append_search_after_five_feed_items():
    feed_items = [
        {
            "title": f"Concrete AI news story {idx}",
            "url": f"https://example.com/feed-{idx}",
            "published": "2026-07-07",
            "snippet": "AI model and product update.",
            "source": "The Verge" if idx < 3 else "TechCrunch",
        }
        for idx in range(5)
    ]
    search_items = [
        {
            "title": "OpenAI | Research & Deployment",
            "url": "https://openai.com/research/",
            "snippet": "AI safety research page.",
        },
    ]

    reply = format_fast_news_reply("帮我查今天最新的 AI 资讯", feed_items, search_items)

    assert reply.count("影响：") == 5
    assert "OpenAI | Research & Deployment" not in reply


def test_fast_news_generic_impact_is_chinese_judgment_not_raw_snippet():
    reply = format_fast_news_reply(
        "帮我查今天最新的 AI 资讯",
        [
            {
                "title": "Infuriating Google commercial imagines AI in history",
                "url": "https://example.com/google-ai-ad",
                "published": "2026-07-07",
                "snippet": '"Group project, but make it 1776." That is how a new commercial opens.',
                "source": "The Verge",
            },
            {
                "title": "AI startup raises new funding",
                "url": "https://example.com/funding",
                "published": "2026-07-07",
                "snippet": "AI startup funding round.",
                "source": "TechCrunch",
            },
        ],
        [],
    )

    assert '"Group project' not in reply
    assert "AI 影响还在向具体行业扩散" in reply
    assert "原文" not in reply


def test_fast_news_generic_impact_hides_raw_snippet():
    impact = news_impact_line({
        "title": "Infuriating Google commercial imagines AI in history",
        "snippet": '"Group project, but make it 1776." That is how a new commercial opens.',
    })

    assert '"Group project' not in impact
    assert "AI 影响还在向具体行业扩散" in impact


def test_fast_research_keeps_later_sources_before_diversity_selection():
    many_items = "\n".join(
        f"""
<item>
  <title>The Verge AI item {idx}</title>
  <link>https://www.theverge.com/{idx}</link>
  <pubDate>Mon, 06 Jul 2026 08:00:00 GMT</pubDate>
  <description>AI model update {idx}</description>
</item>"""
        for idx in range(12)
    )
    observations = [
        {
            "tool": "web_fetch",
            "args": {"url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"},
            "result": f"<?xml version=\"1.0\"?><rss><channel>{many_items}</channel></rss>",
        },
        {
            "tool": "web_fetch",
            "args": {"url": "https://techcrunch.com/category/artificial-intelligence/feed/"},
            "result": """<?xml version="1.0"?><rss><channel>
<item>
  <title>TechCrunch AI item</title>
  <link>https://techcrunch.com/item</link>
  <pubDate>Mon, 06 Jul 2026 09:00:00 GMT</pubDate>
  <description>AI startup update</description>
</item>
</channel></rss>""",
        },
    ]

    items = extract_feed_items(observations, unwrap_tool_payload=lambda value: value)
    selected = select_diverse_feed_items(items, limit=5, per_source=2)

    assert any(item["source"] == "TechCrunch" for item in items)
    assert any(item["source"] == "TechCrunch" for item in selected)
    assert sum(1 for item in selected if item["source"] == "The Verge") <= 2


def test_fast_research_non_ai_news_falls_back_to_single_web_search():
    dispatcher = _FastResearchDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-fast-research-web-search"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("查一下今天科技新闻"))

    assert result["plan"]["intent"] == "fast_research"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["web_search"]
    search_query = dispatcher.calls[0][1]["query"]
    assert search_query == f"查一下今天科技新闻 {date.today().isoformat()}"
    assert search_query in result["text"]


def test_local_html_artifact_planner_targets_desktop_file():
    cmd = _make_commander()

    plan = cmd._plan("帮我做一个番茄钟网页工具，保存到桌面")

    assert plan.intent == "local_html_artifact"
    assert plan.args["kind"] == "pomodoro"
    assert plan.args["title"] == "番茄钟网页工具"
    assert plan.args["path"].endswith("/Desktop/lengxiaobei-artifacts/番茄钟网页工具/index.html")
    assert plan.args["open_after_create"] is False


def test_local_html_artifact_planner_supports_common_tools_without_tool_word():
    cmd = _make_commander()

    todo_plan = cmd._plan("帮我做一个待办清单，保存到桌面")
    calc_plan = cmd._plan("帮我做一个计算器，保存到桌面")

    assert todo_plan.intent == "local_html_artifact"
    assert todo_plan.args["kind"] == "todo"
    assert todo_plan.args["title"] == "待办清单"
    assert calc_plan.intent == "local_html_artifact"
    assert calc_plan.args["kind"] == "calculator"
    assert calc_plan.args["title"] == "计算器"


def test_local_html_artifact_writes_verifies_and_closes_loop():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我做一个番茄钟网页工具，保存到桌面"))

    assert result["plan"]["intent"] == "local_html_artifact"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_run"]["kind"] == "local_artifact"
    assert result["task_run"]["status"] == "completed"
    assert result["task_run"]["artifacts"][0]["kind"] == "html"
    assert result["task_run"]["artifacts"][0]["preview_path"].endswith("/preview.png")
    assert result["task_run"]["verification"]["status"] == "passed"
    assert {action["id"] for action in result["task_run"]["next_actions"]} >= {
        "open",
        "preview",
        "install",
        "remove",
    }
    assert result["task_assessment"]["evidence"]["artifacts"]
    assert result["task_assessment"]["evidence"]["verification"]
    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
        "browser_screenshot",
    ]
    write_args = dispatcher.calls[0][1]
    screenshot_args = dispatcher.calls[2][1]
    assert "番茄钟网页工具" in write_args["path"]
    assert "<!doctype html>" in write_args["content"].lower()
    assert "setInterval" in write_args["content"]
    assert screenshot_args["url"].startswith("file://")
    assert screenshot_args["path"].endswith("/preview.png")
    assert "「番茄钟网页工具」做好了" in result["text"]
    assert "桌面「番茄钟网页工具」" in result["text"]
    assert "预览检查" in result["text"]
    assert write_args["path"] not in result["text"]
    assert "index.html" not in result["text"]
    assert "preview.png" not in result["text"]
    assert "验证：" not in result["text"]
    assert "ok: /tmp/index.html" not in result["text"]


def test_local_html_artifact_generates_todo_app_not_generic_shell():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-todo"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我做一个待办清单，保存到桌面"))

    assert result["plan"]["intent"] == "local_html_artifact"
    assert result["plan"]["args"]["kind"] == "todo"
    html_doc = dispatcher.calls[0][1]["content"]
    assert "待办" in html_doc
    assert "clearDone" in html_doc
    assert "data-filter" in html_doc
    assert "lengxiaobei-todo" in html_doc
    assert "添加一条内容" not in html_doc
    assert result["task_assessment"]["status"] == "completed"


def test_local_html_artifact_generates_calculator_app_not_generic_shell():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-calculator"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我做一个计算器，保存到桌面"))

    assert result["plan"]["intent"] == "local_html_artifact"
    assert result["plan"]["args"]["kind"] == "calculator"
    html_doc = dispatcher.calls[0][1]["content"]
    assert "支持键盘输入数字" in html_doc
    assert "Expression" not in html_doc
    assert "Function(`\"use strict\"; return" in html_doc
    assert "添加一条内容" not in html_doc
    assert result["task_assessment"]["status"] == "completed"


def test_local_markdown_artifact_writes_verifies_and_closes_loop():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-markdown-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我写一份冷小北优化计划文档，保存到桌面"))

    assert result["plan"]["intent"] == "local_markdown_artifact"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
    ]
    write_args = dispatcher.calls[0][1]
    verify_args = dispatcher.calls[1][1]
    assert write_args["path"].endswith("/冷小北优化计划文档/冷小北优化计划文档.md")
    assert write_args["content"].startswith("# 冷小北优化计划文档")
    assert "## 执行步骤" in write_args["content"]
    assert "## 验收清单" in write_args["content"]
    assert verify_args["command"].startswith("test -s ")
    assert "「冷小北优化计划文档.md」写好了" in result["text"]
    assert write_args["path"] not in result["text"]
    assert result["task_assessment"]["evidence"]["artifacts"] == [write_args["path"]]
    assert result["task_assessment"]["evidence"]["verification"] == [verify_args["command"]]
    assert result["task_run"]["kind"] == "local_artifact"
    assert result["task_run"]["status"] == "completed"
    assert result["task_run"]["artifacts"][0]["kind"] == "markdown"
    assert result["task_run"]["artifacts"][0]["path"] == write_args["path"]
    assert result["task_run"]["verification"]["status"] == "passed"
    assert {action["id"] for action in result["task_run"]["next_actions"]} >= {
        "open",
        "remove",
    }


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


def test_local_html_artifact_opens_when_user_asks_to_play():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-open"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("给我做一个贪吃蛇小游戏，做好之后打开，我要玩"))

    assert result["plan"]["intent"] == "local_html_artifact"
    assert result["plan"]["args"]["open_after_create"] is True
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
        "browser_screenshot",
        "shell_exec",
    ]
    assert dispatcher.calls[3][1]["command"].startswith("open ")
    assert "已经帮你打开" in result["text"]


def test_local_html_artifact_installs_desktop_launcher_when_requested():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-desktop-launcher"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("给我做一个贪吃蛇小游戏，做好之后帮我装桌面，我要玩"))

    assert result["plan"]["intent"] == "local_html_artifact"
    assert result["plan"]["args"]["open_after_create"] is True
    assert result["plan"]["args"]["install_desktop_entry"] is True
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
        "browser_screenshot",
        "filesystem_write",
        "shell_exec",
        "shell_exec",
    ]
    launcher_write = dispatcher.calls[3][1]
    chmod_args = dispatcher.calls[4][1]
    open_args = dispatcher.calls[5][1]
    assert launcher_write["path"].endswith("贪吃蛇小游戏 启动.command")
    assert "open " in launcher_write["content"]
    assert chmod_args["command"].startswith("chmod +x ")
    assert open_args["command"].startswith("open ")
    assert "桌面入口也放好了" in result["text"]
    artifacts = result["task_assessment"]["evidence"]["artifacts"]
    assert any(path.endswith("启动.command") for path in artifacts)


def test_recent_artifact_open_prefers_launcher_when_user_asks_for_desktop_entry():
    cmd = _make_commander()
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html",'
        '"launcher_path":"/tmp/lxb/贪吃蛇小游戏 启动.command",'
        '"open_after_create":true}'
    )

    plan = cmd._plan("启动刚才那个桌面入口", session_context=context)

    assert plan.intent == "open_recent_artifact"
    assert plan.args["target_kind"] == "launcher"
    assert plan.args["target_path"] == "/tmp/lxb/贪吃蛇小游戏 启动.command"


def test_new_local_tool_request_is_not_hijacked_by_recent_artifact_context():
    cmd = _make_commander()
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"旧的待办清单小工具","kind":"todo",'
        '"path":"/tmp/lxb/old-todo/index.html",'
        '"launcher_path":"",'
        '"open_after_create":true}'
    )

    plan = cmd._plan(
        "做一个能直接打开使用的待办清单小工具, 完成后告诉我在哪里打开",
        session_context=context,
    )

    assert plan.intent == "local_html_artifact"
    assert plan.args["kind"] == "todo"
    assert plan.args["path"] != "/tmp/lxb/old-todo/index.html"


def test_recent_artifact_install_creates_desktop_launcher_plan():
    cmd = _make_commander()
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html",'
        '"launcher_path":"",'
        '"open_after_create":true}'
    )

    plan = cmd._plan("把刚才那个小游戏装到桌面", session_context=context)

    assert plan.intent == "install_recent_artifact"
    assert plan.args["path"] == "/tmp/lxb/snake/index.html"
    assert plan.args["launcher_path"].endswith("贪吃蛇小游戏 启动.command")
    assert plan.args["open_after_install"] is False


def _explicit_artifact_action_prompt(action: str) -> str:
    return f"""{action}

标题：贪吃蛇小游戏
类型：snake
产物路径：/tmp/lxb/snake/index.html
桌面入口：/tmp/lxb/贪吃蛇小游戏 启动.command

要求：
- 直接执行这个动作。
- 成功或失败都要给出明确结果。"""


def test_explicit_artifact_open_does_not_need_recent_context():
    cmd = _make_commander()

    plan = cmd._plan(_explicit_artifact_action_prompt("打开这个本地产物。"))

    assert plan.intent == "open_recent_artifact"
    assert plan.args["title"] == "贪吃蛇小游戏"
    assert plan.args["path"] == "/tmp/lxb/snake/index.html"
    assert plan.args["target_path"] == "/tmp/lxb/snake/index.html"


def test_explicit_artifact_install_does_not_need_recent_context():
    cmd = _make_commander()

    plan = cmd._plan(_explicit_artifact_action_prompt("把这个本地产物装到桌面。"))

    assert plan.intent == "install_recent_artifact"
    assert plan.args["path"] == "/tmp/lxb/snake/index.html"
    assert plan.args["launcher_path"] == "/tmp/lxb/贪吃蛇小游戏 启动.command"


def test_explicit_artifact_remove_does_not_need_recent_context():
    cmd = _make_commander()

    plan = cmd._plan(_explicit_artifact_action_prompt("删除这个本地产物和相关桌面入口。"))

    assert plan.intent == "remove_recent_artifact"
    assert plan.args["path"] == "/tmp/lxb/snake/index.html"
    assert plan.args["launcher_path"] == "/tmp/lxb/贪吃蛇小游戏 启动.command"
    assert "/tmp/lxb/snake/index.html" in plan.args["delete_targets"]
    assert "/tmp/lxb/贪吃蛇小游戏 启动.command" in plan.args["delete_targets"]


def test_recent_artifact_install_writes_launcher_and_chmods():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-install-recent-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html",'
        '"launcher_path":"/tmp/lxb/贪吃蛇小游戏 启动.command",'
        '"open_after_create":true}'
    )

    result = asyncio.run(cmd.handle_message("把刚才那个装到桌面", session_context=context))

    assert result["plan"]["intent"] == "install_recent_artifact"
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_exec",
        "shell_readonly",
    ]
    launcher_write = dispatcher.calls[0][1]
    chmod_args = dispatcher.calls[1][1]
    verify_args = dispatcher.calls[2][1]
    assert launcher_write["path"] == "/tmp/lxb/贪吃蛇小游戏 启动.command"
    assert "open /tmp/lxb/snake/index.html" in launcher_write["content"]
    assert chmod_args["command"] == "chmod +x '/tmp/lxb/贪吃蛇小游戏 启动.command'"
    assert verify_args["command"] == (
        "test -s '/tmp/lxb/贪吃蛇小游戏 启动.command' "
        "&& test -x '/tmp/lxb/贪吃蛇小游戏 启动.command'"
    )
    assert "桌面入口装好了" in result["text"]
    assert result["task_assessment"]["evidence"]["artifacts"] == [
        "/tmp/lxb/贪吃蛇小游戏 启动.command"
    ]
    assert result["task_assessment"]["evidence"]["verification"] == [verify_args["command"]]


def test_recent_artifact_open_runs_shell_open():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-open-recent-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html",'
        '"launcher_path":"/tmp/lxb/贪吃蛇小游戏 启动.command",'
        '"open_after_create":true}'
    )

    result = asyncio.run(cmd.handle_message("打开刚才那个", session_context=context))

    assert result["plan"]["intent"] == "open_recent_artifact"
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == ["shell_exec"]
    assert dispatcher.calls[0][1]["command"] == "open /tmp/lxb/snake/index.html"
    assert "已打开「贪吃蛇小游戏」" in result["text"]


def test_recent_markdown_artifact_opens_from_context():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-open-recent-markdown-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    context = (
        '[recent_local_artifact] {"intent":"local_markdown_artifact",'
        '"title":"冷小北优化计划文档","kind":"markdown",'
        '"path":"/tmp/lxb/docs/冷小北优化计划文档.md",'
        '"launcher_path":"",'
        '"open_after_create":false}'
    )

    result = asyncio.run(cmd.handle_message("打开刚才那份文档", session_context=context))

    assert result["plan"]["intent"] == "open_recent_artifact"
    assert result["plan"]["args"]["target_path"] == "/tmp/lxb/docs/冷小北优化计划文档.md"
    assert result["plan"]["args"]["target_kind"] == "markdown"
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == ["shell_exec"]
    assert dispatcher.calls[0][1]["command"] == "open '/tmp/lxb/docs/冷小北优化计划文档.md'"


def test_recent_artifact_remove_targets_artifact_dir_and_launcher():
    cmd = _make_commander()
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/Users/panhao/Desktop/lengxiaobei-artifacts/贪吃蛇小游戏/index.html",'
        '"launcher_path":"/Users/panhao/Desktop/贪吃蛇小游戏 启动.command",'
        '"open_after_create":true}'
    )

    plan = cmd._plan("卸载刚才那个小游戏", session_context=context)

    assert plan.intent == "remove_recent_artifact"
    assert plan.args["delete_targets"] == [
        "/Users/panhao/Desktop/lengxiaobei-artifacts/贪吃蛇小游戏",
        "/Users/panhao/Desktop/贪吃蛇小游戏 启动.command",
    ]


def test_recent_markdown_artifact_remove_targets_artifact_dir():
    cmd = _make_commander()
    context = (
        '[recent_local_artifact] {"intent":"local_markdown_artifact",'
        '"title":"冷小北优化计划文档","kind":"markdown",'
        '"path":"/Users/panhao/Desktop/lengxiaobei-artifacts/冷小北优化计划文档/冷小北优化计划文档.md",'
        '"launcher_path":"",'
        '"open_after_create":false}'
    )

    plan = cmd._plan("删掉刚才那份文档", session_context=context)

    assert plan.intent == "remove_recent_artifact"
    assert plan.args["delete_targets"] == [
        "/Users/panhao/Desktop/lengxiaobei-artifacts/冷小北优化计划文档"
    ]


def test_recent_artifact_remove_deletes_targets():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-remove-recent-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html",'
        '"launcher_path":"/tmp/lxb/贪吃蛇小游戏 启动.command",'
        '"open_after_create":true}'
    )

    result = asyncio.run(cmd.handle_message("删掉刚才那个工具", session_context=context))

    assert result["plan"]["intent"] == "remove_recent_artifact"
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == ["filesystem_delete", "filesystem_delete"]
    assert dispatcher.calls[0][1]["path"] == "/tmp/lxb/snake/index.html"
    assert dispatcher.calls[1][1]["path"] == "/tmp/lxb/贪吃蛇小游戏 启动.command"
    assert "「贪吃蛇小游戏」已经删好了，本地页面和桌面入口都清理掉了" in result["text"]
    assert result["task_assessment"]["evidence"]["files_changed"] == [
        "/tmp/lxb/snake/index.html",
        "/tmp/lxb/贪吃蛇小游戏 启动.command",
    ]


def test_recent_html_artifact_revision_reuses_previous_path():
    cmd = _make_commander()
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html","open_after_create":true}'
    )

    plan = cmd._plan("把刚才那个改快点，加一个难度选择", session_context=context)

    assert plan.intent == "local_html_artifact"
    assert plan.args["path"] == "/tmp/lxb/snake/index.html"
    assert plan.args["kind"] == "snake"
    assert plan.args["revision_of"] == "/tmp/lxb/snake/index.html"
    assert plan.args["open_after_create"] is True


def test_natural_feedback_revises_recent_html_artifact_without_explicit_reference():
    cmd = _make_commander()
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html","open_after_create":true}'
    )

    plan = cmd._plan("蛇太快了，看不清", session_context=context)

    assert plan.intent == "local_html_artifact"
    assert plan.args["path"] == "/tmp/lxb/snake/index.html"
    assert plan.args["revision_of"] == "/tmp/lxb/snake/index.html"


def test_recent_html_artifact_revision_writes_visible_update_and_reopens():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-revision"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html","open_after_create":true}'
    )

    result = asyncio.run(
        cmd.handle_message("把刚才那个改快点，换成蓝色，再加难度选择", session_context=context)
    )

    assert result["plan"]["intent"] == "local_html_artifact"
    assert result["plan"]["args"]["revision_of"] == "/tmp/lxb/snake/index.html"
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
        "browser_screenshot",
        "shell_exec",
    ]
    html_doc = dispatcher.files["/tmp/lxb/snake/index.html"]
    assert "let tickMs = 78;" in html_doc
    assert "难度" in html_doc
    assert "#2563eb" in html_doc
    assert "本版调整" in html_doc
    assert "「snake」改好了" in result["text"]


def test_natural_feedback_slows_and_polishes_recent_snake_artifact():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-natural-feedback"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )
    context = (
        '[recent_local_artifact] {"intent":"local_html_artifact",'
        '"title":"贪吃蛇小游戏","kind":"snake",'
        '"path":"/tmp/lxb/snake/index.html","open_after_create":true}'
    )

    result = asyncio.run(
        cmd.handle_message("蛇太快了，还有点丑，弄好看点", session_context=context)
    )

    assert result["plan"]["intent"] == "local_html_artifact"
    assert result["task_assessment"]["status"] == "completed"
    html_doc = dispatcher.files["/tmp/lxb/snake/index.html"]
    assert "let tickMs = 155;" in html_doc
    assert "#14b8a6" in html_doc
    assert "linear-gradient" in html_doc
    assert "「snake」改好了" in result["text"]


def test_local_html_artifact_degrades_when_browser_screenshot_fails():
    dispatcher = _ArtifactDispatcher(screenshot_ok=False)
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-screenshot-fail"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我做一个番茄钟网页工具，保存到桌面"))

    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
        "browser_screenshot",
    ]
    assert result["task_assessment"]["evidence"]["failures"] == [
        "browser_screenshot: playwright unavailable"
    ]
    assert result["task_run"]["status"] == "completed"
    assert result["task_run"]["failure"]["category"] == "partial_failure"
    assert result["task_run"]["verification"]["status"] == "warning"
    assert any(action["id"] == "verify" for action in result["task_run"]["next_actions"])
    assert "预览检查没跑通" in result["text"]
    assert "playwright unavailable" not in result["text"]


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
    assert "代码修改完成" in result["text"]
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
    assert "代码修改没有完成" in result["text"]
