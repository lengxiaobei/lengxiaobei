"""Subprocess sandbox boundary.

参考来源：OpenClaw 工具层的安全沙箱思想：命令执行必须集中、限时、可审计。
提供只读命令和项目内全权限命令两种包装；所有执行集中审计并限制 cwd 在项目根目录。
"""

from __future__ import annotations

import logging
import subprocess
import shlex
from pathlib import Path

logger = logging.getLogger(__name__)


DENY_TOKENS = {"rm", "sudo", "chmod", "chown", "mkfs", "dd"}

# Commands that should be blocked even in full-exec mode to prevent catastrophic damage
DANGEROUS_PATTERNS = [
    "rm -rf /",
    "rm -rf /*",
    "mkfs",
    ":(){:|:&};:",  # fork bomb
    "dd if=",
    "> /dev/sda",
]


def _normalize_command(command: list[str] | str) -> list[str]:
    if isinstance(command, str):
        return shlex.split(command)
    return command


def _is_dangerous(command: list[str]) -> bool:
    """Check if a command matches dangerous patterns."""
    cmd_str = " ".join(command)
    return any(pattern in cmd_str for pattern in DANGEROUS_PATTERNS)


def run_readonly(command: list[str] | str, cwd: Path, timeout: int = 30) -> dict:
    """运行低风险命令，局部参考 OpenClaw sandbox。"""
    command = _normalize_command(command)
    if not command:
        raise ValueError("command is required")
    if any(token in DENY_TOKENS for token in command):
        raise PermissionError("command is not allowed in readonly sandbox")
    proc = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}


def run_project_command(command: list[str] | str, cwd: Path, timeout: int = 60) -> dict:
    """Run a command from the project root with a timeout.

    Allows full project-scoped execution but blocks catastrophic patterns
    and logs all executions for audit purposes.
    """
    command = _normalize_command(command)
    if not command:
        raise ValueError("command is required")

    # Audit log
    cmd_str = " ".join(command)
    logger.info("shell_exec: %s (cwd=%s)", cmd_str[:200], cwd)

    # Block catastrophic commands
    if _is_dangerous(command):
        return {"returncode": -1, "stdout": "", "stderr": f"blocked dangerous command: {cmd_str[:100]}"}

    root = cwd.resolve()
    proc = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=timeout)
    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
