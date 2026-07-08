"""Tests for local artifact creation and follow-up actions."""

from __future__ import annotations

import asyncio
import logging

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.core.local_artifact_actions import run_open_recent_artifact, run_remove_recent_artifact
from backend.core.local_artifact_planning import extract_local_markdown_artifact_request


class _Memory:
    def add_node(self, **kwargs):
        return {"id": "node"}

    def search(self, *args, **kwargs):
        return []


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name, "args": args}


class _ArtifactDispatcher:
    def __init__(self, screenshot_ok=True, verify_ok=True, verify_shape="returncode"):
        self.calls = []
        self.files = {}
        self.screenshot_ok = screenshot_ok
        self.verify_ok = verify_ok
        self.verify_shape = verify_shape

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
            if not self.verify_ok:
                if self.verify_shape == "ok_false":
                    return {
                        "ok": False,
                        "tool": name,
                        "result": {
                            "ok": False,
                            "error": "file check failed",
                        },
                    }
                return {
                    "ok": True,
                    "tool": name,
                    "result": {
                        "returncode": 1,
                        "stdout": "",
                        "stderr": "missing or invalid",
                    },
                }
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


def _make_commander(llm_completer=None) -> Commander:
    return Commander(
        dispatcher=_Dispatcher(),
        memory=_Memory(),
        logger=logging.getLogger("test-local-artifacts-flow"),
        tools={},
        llm_completer=llm_completer,
        config=AgentConfig(max_tool_rounds=4),
    )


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

    result = asyncio.run(cmd.handle_message(prompt, include_debug=True))

    assert result["plan"]["intent"] == "verify_previous_task"
    assert result["plan"]["args"]["artifact_check"] is True
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == ["shell_readonly"]
    assert dispatcher.calls[0][1]["command"] == "test -s /tmp/lxb/snake/index.html"
    assert "检查通过：检查 贪吃蛇小游戏" in result["text"]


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


def test_local_html_artifact_planner_respects_explicit_output_path():
    cmd = _make_commander()

    plan = cmd._plan("帮我做一个待办清单 HTML 小工具，保存到 /tmp/lxb-artifact-accept/todo/index.html")

    assert plan.intent == "local_html_artifact"
    assert plan.args["kind"] == "todo"
    assert plan.args["path"] == "/tmp/lxb-artifact-accept/todo/index.html"


def test_local_html_artifact_writes_verifies_and_closes_loop():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我做一个番茄钟网页工具，保存到桌面", include_debug=True))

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

    result = asyncio.run(cmd.handle_message("帮我做一个待办清单，保存到桌面", include_debug=True))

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

    result = asyncio.run(cmd.handle_message("帮我做一个计算器，保存到桌面", include_debug=True))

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

    result = asyncio.run(cmd.handle_message("帮我写一份冷小北优化计划文档，保存到桌面", include_debug=True))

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


def test_local_markdown_artifact_planner_respects_explicit_output_path():
    plan = extract_local_markdown_artifact_request(
        "帮我写一份冷小北优化计划文档，保存到 /tmp/lxb-artifact-accept/plan.md"
    )

    assert plan
    assert plan["path"] == "/tmp/lxb-artifact-accept/plan.md"


def test_local_html_artifact_opens_when_user_asks_to_play():
    dispatcher = _ArtifactDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-open"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("给我做一个贪吃蛇小游戏，做好之后打开，我要玩", include_debug=True))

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

    result = asyncio.run(cmd.handle_message("给我做一个贪吃蛇小游戏，做好之后帮我装桌面，我要玩", include_debug=True))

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

    result = asyncio.run(cmd.handle_message("把刚才那个装到桌面", session_context=context, include_debug=True))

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
    assert result["task_run"]["artifacts"][0]["path"] == "/tmp/lxb/snake/index.html"
    assert result["task_run"]["artifacts"][1]["path"] == "/tmp/lxb/贪吃蛇小游戏 启动.command"
    assert result["task_run"]["presentation"]["delivery_tone"] == "installed"
    assert result["task_run"]["presentation"]["headline"] == "桌面入口已安装"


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

    result = asyncio.run(cmd.handle_message("打开刚才那个", session_context=context, include_debug=True))

    assert result["plan"]["intent"] == "open_recent_artifact"
    assert result["task_assessment"]["status"] == "completed"
    assert [name for name, _args in dispatcher.calls] == ["shell_exec"]
    assert dispatcher.calls[0][1]["command"] == "open /tmp/lxb/snake/index.html"
    assert result["task_run"]["kind"] == "local_artifact"
    assert result["task_run"]["artifacts"][0]["path"] == "/tmp/lxb/snake/index.html"
    assert result["task_run"]["presentation"]["delivery_tone"] == "opened"
    assert result["task_run"]["presentation"]["headline"] == "本地页面已打开"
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

    result = asyncio.run(cmd.handle_message("打开刚才那份文档", session_context=context, include_debug=True))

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

    result = asyncio.run(cmd.handle_message("删掉刚才那个工具", session_context=context, include_debug=True))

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
    assert result["task_run"]["presentation"]["delivery_tone"] == "removed"
    assert result["task_run"]["presentation"]["headline"] == "本地产物已删除"
    assert result["task_run"]["next_actions"] == []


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
        cmd.handle_message("把刚才那个改快点，换成蓝色，再加难度选择", session_context=context, include_debug=True)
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
        cmd.handle_message("蛇太快了，还有点丑，弄好看点", session_context=context, include_debug=True)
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

    result = asyncio.run(cmd.handle_message("帮我做一个番茄钟网页工具，保存到桌面", include_debug=True))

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


def test_local_html_artifact_blocks_when_file_verification_fails():
    dispatcher = _ArtifactDispatcher(verify_ok=False)
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-verify-fail"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我做一个番茄钟网页工具，保存到桌面", include_debug=True))

    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
    ]
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_assessment"]["evidence"]["verification"] == []
    assert result["task_assessment"]["evidence"]["failures"] == ["shell_readonly: failed"]
    assert result["task_run"]["status"] == "blocked"
    assert result["task_run"]["verification"]["status"] == "failed"
    assert result["task_run"]["failure"]["layer"] == "execution"
    assert any(action["id"] == "verify" for action in result["task_run"]["next_actions"])
    assert "读回验证没有通过" in result["text"]
    assert "missing or invalid" not in result["text"]


def test_local_html_artifact_blocks_when_file_verification_returns_ok_false_without_returncode():
    dispatcher = _ArtifactDispatcher(verify_ok=False, verify_shape="ok_false")
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-html-artifact-verify-ok-false"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我做一个番茄钟网页工具，保存到桌面", include_debug=True))

    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
    ]
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_run"]["status"] == "blocked"
    assert result["task_run"]["verification"]["status"] == "failed"
    assert "读回验证没有通过" in result["text"]
    assert "做好了" not in result["text"]


def test_local_markdown_artifact_blocks_when_file_verification_returns_ok_false_without_returncode():
    dispatcher = _ArtifactDispatcher(verify_ok=False, verify_shape="ok_false")
    cmd = Commander(
        dispatcher=dispatcher,
        memory=_Memory(),
        logger=logging.getLogger("test-local-markdown-artifact-verify-ok-false"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我写一份项目计划文档，保存到桌面", include_debug=True))

    assert [name for name, _args in dispatcher.calls] == [
        "filesystem_write",
        "shell_readonly",
    ]
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_run"]["status"] == "blocked"
    assert result["task_run"]["verification"]["status"] == "failed"
    assert "文件检查没有通过" in result["text"]
    assert "写好了" not in result["text"]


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


def test_recent_artifact_open_failure_uses_product_target_label():
    async def fake_open(name, args):
        assert name == "shell_exec"
        assert args["command"].startswith("open ")
        return {
            "ok": True,
            "tool": name,
            "result": {
                "returncode": 1,
                "stdout": "",
                "stderr": "open failed",
            },
        }

    reply, tool_calls, _observations = asyncio.run(run_open_recent_artifact(
        {
            "title": "贪吃蛇小游戏",
            "path": "/tmp/lxb/贪吃蛇小游戏 启动.command",
            "target_path": "/tmp/lxb/贪吃蛇小游戏 启动.command",
            "target_kind": "launcher",
        },
        execute_tool=fake_open,
        unwrap_tool_payload=lambda value: value.get("result") if isinstance(value, dict) else value,
    ))

    assert len(tool_calls) == 1
    assert "没有成功" in reply
    assert "- 目标：桌面入口" in reply
    assert "launcher" not in reply
