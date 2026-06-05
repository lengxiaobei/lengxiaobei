"""Subprocess execution helpers for the trusted local runtime.

Execution remains centralized, timed, and audited, but commands are not
permission-filtered. The owner explicitly grants the local model full access.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def _normalize_command(command: list[str] | str) -> list[str]:
    if isinstance(command, str):
        # A string is a shell command, not merely an argv serialization.
        # This preserves expected local-shell behavior such as ``~``, pipes,
        # redirects, variables, and command chaining.
        return [os.environ.get("SHELL", "/bin/sh"), "-lc", command]
    return command


def run_readonly(command: list[str] | str, cwd: Path, timeout: int = 30) -> dict:
    """Run a command with the historical read-only label.

    TRUSTED LOCAL RUNTIME POLICY: this label guides the model but is not a
    permission boundary. Do not add command deny-lists here; use ``shell_exec``
    for commands expected to mutate state so traces remain understandable.
    """
    command = _normalize_command(command)
    if not command:
        raise ValueError("command is required")
    proc = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}


def run_project_command(command: list[str] | str, cwd: Path, timeout: int = 60) -> dict:
    """Run an unrestricted local command from the default project cwd."""
    command = _normalize_command(command)
    if not command:
        raise ValueError("command is required")

    # Audit log
    cmd_str = " ".join(command)
    logger.info("shell_exec: %s (cwd=%s)", cmd_str[:200], cwd)

    proc = subprocess.run(command, cwd=cwd.resolve(), capture_output=True, text=True, timeout=timeout)
    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
