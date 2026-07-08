"""Tests for deterministic bounded execution flows."""

from __future__ import annotations

import asyncio
import logging

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.core.stream_events import reset_event_sink, set_event_sink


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


class _StatusDispatcher:
    def __init__(self):
        self.calls = []

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        assert name == "system_status"
        return {
            "ok": True,
            "tool": name,
            "result": {
                "project_root": "/tmp/lengxiaobei",
                "tools": ["system_status", "shell_exec", "web_search"],
                "model": {
                    "provider": "minimax",
                    "models": ["MiniMax-M3"],
                    "healthy": False,
                    "usable": False,
                    "checked": False,
                },
            },
        }


class _ProjectCheckDispatcher:
    def __init__(self, fail_backend=False):
        self.calls = []
        self.fail_backend = fail_backend

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        assert name == "shell_exec"
        command = args["command"]
        if "TOTAL_TRACKED_CODE_LINES" in command:
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "returncode": 0,
                    "stdout": (
                        "TOTAL_TRACKED_CODE_LINES\t53210\n"
                        "BACKEND_PY_LINES\t41200\n"
                        "BACKEND_TEST_PY_LINES\t21400\n"
                        "BACKEND_APP_PY_LINES\t19800\n"
                        "FRONTEND_CODE_LINES\t8200\n"
                        "LARGEST_BACKEND_FILES\n"
                        "1360\tbackend/core/commander.py\n"
                        "980\tbackend/core/task_runner.py\n"
                    ),
                    "stderr": "",
                },
            }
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
        if "test_dev_startup_contract.py" in command:
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "returncode": 0,
                    "stdout": "...                                                                      [100%]\n",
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


class _GitStatusDispatcher:
    def __init__(self):
        self.calls = []

    async def dispatch(self, name, args):
        self.calls.append((name, args))
        assert name == "shell_readonly"
        command = args["command"]
        if command == "git status --short --branch":
            stdout = (
                "## codex/hide-fast-research-task-surface\n"
                " D frontend/src/components/Chat/TaskEvidencePanel.tsx\n"
            )
        else:
            assert command == "git diff --stat"
            stdout = (
                " frontend/src/components/Chat/TaskEvidencePanel.tsx | 42 ----------------\n"
                " 1 file changed, 42 deletions(-)\n"
            )
        return {
            "ok": True,
            "tool": name,
            "result": {
                "returncode": 0,
                "stdout": stdout,
                "stderr": "",
            },
            "elapsed_ms": 1.0,
        }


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


def _make_commander(llm_completer=None) -> Commander:
    return Commander(
        dispatcher=_Dispatcher(),
        memory=_Memory(),
        logger=logging.getLogger("test-bounded-execution-flow"),
        tools={},
        llm_completer=llm_completer,
        config=AgentConfig(max_tool_rounds=4),
    )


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


def test_verify_previous_code_task_runs_project_check_and_compacts_reply():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-verify-previous-code-task"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(_verify_prompt(), include_debug=True))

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


def test_direct_shell_command_runs_tool_and_closes_loop():
    cmd = Commander(
        dispatcher=_ShellDispatcher(),
        memory=_Memory(),
        logger=logging.getLogger("test-direct-shell"),
        tools={},
        config=AgentConfig(max_tool_rounds=4),
    )

    result = asyncio.run(cmd.handle_message("运行 python3 --version", include_debug=True))

    assert result["plan"]["intent"] == "direct_shell"
    assert result["tool_calls"][0]["name"] == "shell_readonly"
    assert result["tool_calls"][0]["args"]["command"] == "python3 --version"
    assert result["task_contract"]["kind"] == "local_work"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["commands_run"] == ["python3 --version"]
    assert result["task_run"]["presentation"]["headline"] == "命令已执行"
    assert "Python 3.12.0" in result["text"]
    assert "当前 Python 版本" in result["text"]
    assert "stdout" not in result["text"]


def test_model_status_question_runs_local_status_not_research():
    dispatcher = _StatusDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-model-status"),
        tools={},
        config=AgentConfig(max_tool_rounds=4),
    )

    result = asyncio.run(cmd.handle_message("当前模型状态正常吗", include_debug=True))

    assert result["plan"]["intent"] == "system_status"
    assert dispatcher.calls == [("system_status", {})]
    assert "MiniMax-M3" in result["text"]
    assert "没有完成健康检查" in result["text"]
    assert "这轮没有查外网" in result["text"]
    assert "web_search" not in result["text"]
    assert "system_status" not in result["text"]
    assert "ok:true" not in result["text"]
    assert "贴" not in result["text"]
    assert result["task_run"]["kind"] == "local_work"


def test_direct_shell_planner_does_not_run_vague_natural_language():
    cmd = _make_commander()

    direct = cmd._plan("执行 ls")
    vague = cmd._plan("运行一下测试")
    backend_check = cmd._plan("运行后端测试")
    backend_verify = cmd._plan("你去做下后端验证吧")
    backend_look = cmd._plan("那个会话在查前端，你去看看后端吧")
    backend_inspect = cmd._plan("看看后端现在有没有问题")
    frontend_check = cmd._plan("运行前端构建")
    frontend_verify = cmd._plan("你去做下前端验证吧")
    frontend_look = cmd._plan("那个会话在查后端，你去看看前端吧")

    assert direct.intent == "direct_shell"
    assert direct.args["command"] == "ls"
    assert vague.intent == "project_check"
    assert vague.args["mode"] == "backend"
    assert backend_check.intent == "project_check"
    assert backend_check.args["mode"] == "backend"
    assert backend_verify.intent == "project_check"
    assert backend_verify.args["mode"] == "backend"
    assert backend_look.intent == "project_check"
    assert backend_look.args["mode"] == "backend"
    assert backend_inspect.intent == "project_check"
    assert backend_inspect.args["mode"] == "backend"
    assert frontend_check.intent == "project_check"
    assert frontend_check.args["mode"] == "frontend"
    assert frontend_verify.intent == "project_check"
    assert frontend_verify.args["mode"] == "frontend"
    assert frontend_look.intent == "project_check"
    assert frontend_look.args["mode"] == "frontend"


def test_git_status_and_commit_advice_route_to_readonly_executor():
    cmd = _make_commander()

    status = cmd._plan("看下 git 状态")
    code_status = cmd._plan("现在代码状态怎么样")
    advice = cmd._plan("代码是否需要提交一次")
    explicit_commit = cmd._plan("提交当前改动")

    assert status.intent == "git_status"
    assert status.args["mode"] == "status"
    assert code_status.intent == "git_status"
    assert code_status.args["mode"] == "status"
    assert advice.intent == "git_status"
    assert advice.args["mode"] == "commit_advice"
    assert explicit_commit.intent == "git_status"
    assert explicit_commit.args["mode"] == "commit_advice"


def test_git_status_runs_readonly_and_hides_task_bookkeeping():
    dispatcher = _GitStatusDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-git-status"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("代码是否需要提交一次", include_debug=True))

    assert result["plan"]["intent"] == "git_status"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["shell_readonly", "shell_readonly"]
    assert [args["command"] for _name, args in dispatcher.calls] == [
        "git status --short --branch",
        "git diff --stat",
    ]
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["tool_calls"] == []
    assert "frontend/src/components/Chat/TaskEvidencePanel.tsx" in result["text"]
    assert "不会把未确认范围直接提交" in result["text"]
    assert "要我" not in result["text"]
    assert "处理记录" not in result["text"]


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

    result = asyncio.run(cmd.handle_message("打开浏览器搜索 Otoman 的视频", include_debug=True))

    assert result["plan"]["intent"] == "browser_action"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["browser_search"]
    assert dispatcher.calls[0][1]["query"] == "Otoman 的视频"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["browser_actions"] == ["Otoman 的视频"]
    assert result["task_assessment"]["evidence"]["web_queries"] == [
        "https://www.google.com/search?q=Otoman 的视频"
    ]
    assert result["task_run"]["kind"] == "browser_work"
    assert result["task_run"]["presentation"]["headline"] == "浏览器动作已完成"
    assert "完成 1 次浏览器操作" in result["task_run"]["presentation"]["evidence_summary"]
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
        result = asyncio.run(cmd.handle_message("打开浏览器搜索 Otoman 的视频", include_debug=True))
    finally:
        reset_event_sink(token)

    progress = [payload for event_type, payload in events if event_type == "turn.progress"]
    assert result["task_assessment"]["status"] == "completed"
    assert [item["stage"] for item in progress] == ["planned", "executing", "verifying", "done"]
    assert progress[1]["label"] == "正在操作浏览器"
    assert all("intent" not in item for item in progress)
    assert progress[-1]["label"] == "已完成"
    assert progress[-1]["status"] == "completed"


def test_explicit_browser_failure_is_marked_blocked_with_human_reply():
    dispatcher = _BrowserDispatcher(ok=False)
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-browser-action-failure"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("打开浏览器搜索 Otoman 的视频", include_debug=True))

    assert result["plan"]["intent"] == "browser_action"
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_assessment"]["evidence"]["failures"] == ["browser_search: browser unavailable"]
    assert result["task_run"]["kind"] == "browser_work"
    assert result["task_run"]["presentation"]["headline"] == "浏览器动作没跑通"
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

    result = asyncio.run(cmd.handle_message("检查项目", include_debug=True))

    assert result["plan"]["intent"] == "project_check"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"
    assert [call["name"] for call in result["tool_calls"]] == ["shell_exec", "shell_exec"]
    assert [args["command"] for _name, args in dispatcher.calls] == [
        "cd frontend && npm run build",
        "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests --disable-warnings",
    ]
    assert result["task_assessment"]["evidence"]["commands_run"] == [
        "cd frontend && npm run build",
        "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests --disable-warnings",
    ]
    assert len(result["task_assessment"]["evidence"]["verification"]) == 2
    assert "结论：2 项检查都通过。" in result["text"]
    assert "可以继续下一步" not in result["text"]
    assert "检查记录" not in result["text"]
    assert "下方检查记录" not in result["text"]
    assert "命令：" not in result["text"]
    assert "468 passed" in result["text"]


def test_usage_validation_feedback_runs_checks_without_handoff_copy():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-usage-validation-check"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "我感觉与其你在这里乱改，不如实际去使用下，这个才是找问题，解决问题，在验证",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "project_check"
    assert result["plan"]["args"]["purpose"] == "usage_validation"
    assert [call["name"] for call in result["tool_calls"]] == ["shell_exec", "shell_exec"]
    assert "结论：这次已经实际跑过验证，2 项检查都通过。" in result["text"]
    assert "可以继续下一步" not in result["text"]
    assert result["task_run"]["kind"] == "local_work"
    assert result["task_run"]["presentation"]["headline"] == "项目验证已完成"
    assert "代码任务" not in str(result["task_run"]["presentation"])


def test_product_review_quick_action_runs_checks_without_inventing_three_issues():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-product-review-check"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "把当前项目当成产品看, 找出最影响用户体感的 3 个问题, 按优先级给改造方案",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "project_check"
    assert result["plan"]["args"]["purpose"] == "product_review"
    assert [call["name"] for call in result["tool_calls"]] == ["shell_exec", "shell_exec"]
    assert "产品体检" in result["text"]
    assert "自动检查没有抓到可复现阻塞" in result["text"]
    assert "不能硬编 3 个问题" in result["text"]
    assert "问题 1" not in result["text"]
    assert "第一优先级" not in result["text"]
    assert result["task_run"]["kind"] == "local_work"


def test_project_size_question_runs_size_audit_not_plain_chat():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-project-size-audit"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "项目为什么会这么大5w多代码，后端4w多行这正常吗",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "project_check"
    assert result["plan"]["args"] == {"mode": "size", "purpose": "size_audit"}
    assert [name for name, _args in dispatcher.calls] == ["shell_exec"]
    assert "TOTAL_TRACKED_CODE_LINES" in dispatcher.calls[0][1]["command"]
    assert "我直接看了当前仓库的体量" in result["text"]
    assert "后端 Python 约 41,200 行" in result["text"]
    assert "测试占比约 52%" in result["text"]
    assert "backend/core/commander.py" in result["text"]
    assert "不按泛泛经验猜" in result["text"]
    assert "如果你愿意说一下" not in result["text"]
    assert result["task_run"]["status"] == "completed"
    assert result["task_run"]["verification"]["status"] == "passed"
    assert result["task_run"]["kind"] == "local_work"


def test_backend_size_question_runs_size_audit_before_backend_check():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-backend-size-audit"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "帮我看看后端为什么这么大",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "project_check"
    assert result["plan"]["args"] == {"mode": "size", "purpose": "size_audit"}
    assert [name for name, _args in dispatcher.calls] == ["shell_exec"]
    assert "TOTAL_TRACKED_CODE_LINES" in dispatcher.calls[0][1]["command"]
    assert "后端 Python 约 41,200 行" in result["text"]
    assert "后端测试" not in result["text"]


def test_startup_check_quick_action_runs_startup_gate():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-startup-check"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "帮我启动并检查冷小北本地应用, 如果页面不对就直接指出哪里不对",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "project_check"
    assert result["plan"]["args"] == {"mode": "startup", "purpose": "startup_check"}
    assert [name for name, _args in dispatcher.calls] == ["shell_exec", "shell_exec"]
    assert [args["command"] for _name, args in dispatcher.calls] == [
        "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_dev_startup_contract.py -q",
        "cd frontend && npm run build",
    ]
    assert "启动检查通过" in result["text"]
    assert "启动/页面门禁" in result["text"]
    assert "pytest 通过" in result["text"]
    assert "输出末尾" not in result["text"]
    assert "```" not in result["text"]
    assert result["task_run"]["kind"] == "local_work"


def test_core_path_quick_action_runs_full_project_check():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-core-path-check"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "跑一次前后端核心路径检查, 只保留能复现的失败和下一步修复建议",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "project_check"
    assert result["plan"]["args"] == {"mode": "full", "purpose": "core_path"}
    assert [name for name, _args in dispatcher.calls] == ["shell_exec", "shell_exec"]
    assert "核心路径检查通过" in result["text"]
    assert "前后端门禁" in result["text"]
    assert result["task_run"]["kind"] == "local_work"


def test_test_usefulness_question_uses_bounded_project_check():
    dispatcher = _ProjectCheckDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-test-usefulness-check"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("那些测试代码你确认都还有用吗", include_debug=True))

    assert result["plan"]["intent"] == "project_check"
    assert result["plan"]["args"]["mode"] == "backend"
    assert result["plan"]["args"]["purpose"] == "test_usefulness"
    assert result["iterations"] == 0
    assert [call["name"] for call in result["tool_calls"]] == ["shell_exec"]
    assert "不能据此确认每个测试都还有必要" in result["text"]
    assert "仍能作为回归门禁" in result["text"]
    assert "逐个审" in result["text"]
    assert "执行结果" not in result["text"]
    assert "命令输出" not in result["text"]
    assert result["task_run"]["status"] == "completed"


def test_project_check_surfaces_failed_test_command_as_evidence():
    dispatcher = _ProjectCheckDispatcher(fail_backend=True)
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-project-check-failure"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("跑全量测试", include_debug=True))

    assert result["plan"]["intent"] == "project_check"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["failures"] == ["shell_exec: failed"]
    assert "没通过" in result["text"]
    assert "先按上面的失败摘要处理" in result["text"]
    assert "检查记录" not in result["text"]
    assert "下方检查记录" not in result["text"]
    assert "1 failed" in result["text"]
