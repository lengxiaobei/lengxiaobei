"""Bounded read-only git status executor."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]


async def run_git_status(
    plan: Any,
    execute_tool: ToolExecutor,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Inspect repository state without entering the LLM loop or committing."""
    mode = str(plan.args.get("mode") or "status")
    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    for label, command in (
        ("分支/工作区状态", "git status --short --branch"),
        ("变更摘要", "git diff --stat"),
    ):
        args = {"command": command, "timeout": 30, "label": label}
        result = await execute_tool("shell_readonly", {
            "command": command,
            "timeout": 30,
        })
        tool_calls.append({"name": "shell_readonly", "args": args, "result": result})
        observations.append({"tool": "shell_readonly", "args": args, "result": result})

    return format_git_status_reply(mode, observations), tool_calls, observations


def format_git_status_reply(mode: str, observations: list[dict[str, Any]]) -> str:
    status_payload = _payload(observations[0].get("result")) if observations else {}
    diff_payload = _payload(observations[1].get("result")) if len(observations) > 1 else {}
    status_stdout = _stdout(status_payload)
    diff_stdout = _stdout(diff_payload)
    status_returncode = _returncode(status_payload)
    diff_returncode = _returncode(diff_payload)

    if status_returncode not in (0, None):
        return _failure_reply("git status --short --branch", status_payload)
    if diff_returncode not in (0, None):
        return _failure_reply("git diff --stat", diff_payload)

    branch, changes = parse_short_status(status_stdout)
    branch_line = f"当前分支：`{branch}`" if branch else "当前分支：未能从 git status 输出里识别。"

    if not changes:
        if mode == "commit_advice":
            return f"{branch_line}\n\n工作区是干净的，现在没有需要提交的改动。"
        return f"{branch_line}\n\n工作区是干净的。"

    lines = [branch_line, "", "未提交改动："]
    lines.extend(f"- `{item}`" for item in changes[:20])
    if len(changes) > 20:
        lines.append(f"- 另外还有 {len(changes) - 20} 项改动未展开")

    if diff_stdout.strip():
        lines.extend(["", "变更摘要：", _fenced(diff_stdout.strip()[:1600])])

    if mode == "commit_advice":
        lines.extend([
            "",
            "结论：有未提交改动，但我不会把未确认范围直接提交。先确认这些改动是否属于当前任务；确认后再做一次明确提交。",
        ])
    else:
        lines.extend([
            "",
            "只做了状态检查，没有提交任何东西。",
        ])
    return "\n".join(lines)


def parse_short_status(stdout: str) -> tuple[str, list[str]]:
    branch = ""
    changes: list[str] = []
    for raw_line in (stdout or "").splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        if line.startswith("## "):
            branch = line[3:].strip()
            continue
        changes.append(line.strip())
    return branch, changes


def _payload(result: Any) -> Any:
    if isinstance(result, dict) and "result" in result:
        return result.get("result")
    return result


def _stdout(payload: Any) -> str:
    if isinstance(payload, dict):
        return str(payload.get("stdout") or "")
    return str(payload or "")


def _stderr(payload: Any) -> str:
    if isinstance(payload, dict):
        return str(payload.get("stderr") or payload.get("error") or "")
    return ""


def _returncode(payload: Any) -> int | None:
    if isinstance(payload, dict) and "returncode" in payload:
        code = payload.get("returncode")
        return code if isinstance(code, int) else None
    return None


def _failure_reply(command: str, payload: Any) -> str:
    reason = _stderr(payload) or _stdout(payload) or "没有返回可读错误。"
    return (
        "没能读取 git 状态。\n"
        f"- 命令：`{command}`\n"
        f"- 原因：{reason[:600]}\n\n"
        "没有提交任何东西。"
    )


def _fenced(text: str) -> str:
    return "```text\n" + text + "\n```"
