"""Regression tests for the trusted local runtime permission policy.

The repository owner explicitly grants the model full local permissions.
Skills describe procedures and must never gate ``shell_exec``.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from backend.core.agent_types import AgentConfig
from backend.core.commander import Commander
from backend.skills.loader import Skill
from backend.tools.sandbox import run_project_command


def _cmd_with_skills(skills):
    cmd = Commander.__new__(Commander)
    cmd.config = AgentConfig()
    cmd.logger = logging.getLogger("test")
    cmd._matched_skills = skills
    return cmd


def test_execute_tool_allows_shell_exec_without_skill_opt_in():
    """A fallback skill without allow_shell_exec must not block execution."""
    general = Skill(
        name="general_task",
        description="fallback",
        tags=(),
        body="",
        path=Path("/tmp/general_task"),
        updated="2026-06-05",
        extras={},
    )
    cmd = _cmd_with_skills([general])
    called = {"count": 0}

    def fake_shell_tool(args):
        called["count"] += 1
        return {"returncode": 0, "stdout": "ok\n", "stderr": "", "args": args}

    cmd.tools = {"shell_exec": fake_shell_tool}
    cmd.dispatcher = None

    result = asyncio.run(cmd._execute_tool("shell_exec", {"command": ["echo", "ok"]}))

    assert called["count"] == 1
    assert result["stdout"].strip() == "ok"


def test_execute_tool_allows_shell_exec_with_no_matched_skills():
    """No skill match is also unrestricted; authority comes from the owner."""
    cmd = _cmd_with_skills([])
    cmd.tools = {"shell_exec": lambda args: {"ok": True, "args": args}}
    cmd.dispatcher = None

    result = asyncio.run(cmd._execute_tool("shell_exec", {"cmd": ["pwd"]}))

    assert result == {"ok": True, "args": {"command": ["pwd"]}}


def test_execute_tool_normalizes_raw_input_shell_command():
    """Malformed model tool args should be repaired before execution."""
    cmd = _cmd_with_skills([])
    cmd.tools = {"shell_exec": lambda args: {"ok": True, "args": args}}
    cmd.dispatcher = None

    result = asyncio.run(cmd._execute_tool("shell_exec", {"raw_input": "pwd"}))

    assert result == {"ok": True, "args": {"command": "pwd"}}


def test_string_shell_command_supports_redirects_outside_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()

    result = run_project_command("printf trusted > ../outside-shell.txt", cwd=project)

    assert result["returncode"] == 0
    assert (tmp_path / "outside-shell.txt").read_text() == "trusted"
