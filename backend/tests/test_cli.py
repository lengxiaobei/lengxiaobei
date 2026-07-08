"""CLI adapter regressions."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import subprocess
import sys
from typing import Any

from backend import cli


class _Stdin(io.StringIO):
    def isatty(self) -> bool:
        return False


class _Commander:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def handle_message(
        self,
        message: str,
        *,
        channel: str = "web",
        session_context: str = "",
        session_id: str | None = None,
        include_debug: bool = False,
    ) -> dict[str, Any]:
        self.calls.append({
            "message": message,
            "channel": channel,
            "session_context": session_context,
            "session_id": session_id,
            "include_debug": include_debug,
        })
        return {
            "text": f"收到：{message}",
            "plan": {"intent": "chat", "tool": None},
            "task_contract": None,
            "task_assessment": None,
            "task_run": None,
            "tool_calls": [],
            "iterations": 1,
            "elapsed_ms": 12.3,
            "run_id": "run-cli",
            "skill_hits": [],
        }


class _Runtime:
    def __init__(self) -> None:
        self.commander = _Commander()
        self.touches: list[str] = []

    def touch_activity(self, source: str = "user") -> None:
        self.touches.append(source)


def test_read_message_joins_args_before_stdin() -> None:
    args = cli.build_parser().parse_args(["你好", "冷小北"])

    assert cli.read_message(args, _Stdin("ignored")) == "你好 冷小北"


def test_read_message_uses_pipe_when_no_args() -> None:
    args = cli.build_parser().parse_args([])

    assert cli.read_message(args, _Stdin("从管道来的任务\n")) == "从管道来的任务"


def test_configure_cli_logging_is_quiet_by_default() -> None:
    root = logging.getLogger()
    previous = root.level
    try:
        cli.configure_cli_logging(verbose=False)
        assert root.level == logging.CRITICAL
        assert not root.isEnabledFor(logging.ERROR)
        cli.configure_cli_logging(verbose=True)
        assert root.level == logging.INFO
        assert root.isEnabledFor(logging.ERROR)
    finally:
        root.setLevel(previous)


def test_format_text_result_is_plain_by_default() -> None:
    text = cli.format_text_result({
        "text": "在，我听着。",
        "plan": {"intent": "chat"},
        "tool_calls": [{"name": "x"}],
        "iterations": 1,
    })

    assert text == "在，我听着。\n"
    assert "plan:" not in text
    assert "tool_calls:" not in text
    assert "actions:" not in text


def test_format_text_result_can_show_plan_for_debug() -> None:
    text = cli.format_text_result({
        "text": "处理完了",
        "plan": {"intent": "local_file_read", "tool": "filesystem_read"},
        "task_run": {"actions": [{"label": "读取文件", "status": "done"}]},
        "iterations": 0,
    }, show_plan=True)

    assert "处理完了" in text
    assert "plan: local_file_read -> filesystem_read" in text
    assert "actions: 1" in text
    assert "tool_calls:" not in text


def test_format_text_result_show_plan_uses_raw_result_not_public_subset() -> None:
    text = cli.format_text_result({
        "text": "在，我听着。",
        "plan": {"intent": "chat", "tool": None},
        "tool_calls": [],
        "iterations": 1,
        "task_run": None,
    }, show_plan=True)

    assert "plan: chat" in text
    assert "plan: unknown" not in text


def test_format_text_result_show_plan_does_not_count_raw_tool_calls() -> None:
    text = cli.format_text_result({
        "text": "处理完了",
        "plan": {"intent": "local_file_read", "tool": "filesystem_read"},
        "tool_calls": [{"name": "filesystem_read"}, {"name": "shell_exec"}],
        "iterations": 0,
    }, show_plan=True)

    assert "actions: 0" in text
    assert "tool_calls:" not in text


def test_run_once_uses_runtime_commander_without_web() -> None:
    runtime = _Runtime()

    result = asyncio.run(cli.run_once(
        "普通聊天不要任务卡",
        channel="cli-test",
        session_context="[user] 上下文",
        runtime=runtime,
    ))

    assert result["text"] == "收到：普通聊天不要任务卡"
    assert runtime.touches == ["cli-test"]
    assert runtime.commander.calls == [{
        "message": "普通聊天不要任务卡",
        "channel": "cli-test",
        "session_context": "[user] 上下文",
        "session_id": None,
        "include_debug": False,
    }]


def test_main_prints_text_from_cli_runtime(monkeypatch, capsys) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(cli, "build_runtime", lambda **_kwargs: runtime)

    assert cli.main(["你好"]) == 0

    captured = capsys.readouterr()
    assert captured.out == "收到：你好\n"
    assert runtime.commander.calls[0]["channel"] == "cli"
    assert runtime.commander.calls[0]["include_debug"] is False


def test_main_show_plan_requests_debug_result(monkeypatch, capsys) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(cli, "build_runtime", lambda **_kwargs: runtime)

    assert cli.main(["--show-plan", "你好"]) == 0

    captured = capsys.readouterr()
    assert "plan: chat" in captured.out
    assert runtime.commander.calls[0]["include_debug"] is True


def test_main_json_prints_structured_result(monkeypatch, capsys) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(cli, "build_runtime", lambda **_kwargs: runtime)

    assert cli.main(["--json", "你好"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["text"] == "收到：你好"
    assert "plan" not in payload
    assert "tool_calls" not in payload
    assert "skill_hits" not in payload


def test_cli_file_entrypoint_can_print_help_from_repo_root() -> None:
    result = subprocess.run(
        [sys.executable, "backend/cli.py", "--help"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "Run one LengXiaobei agent turn" in result.stdout
