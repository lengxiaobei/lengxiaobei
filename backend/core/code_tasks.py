"""Code task and failure-recovery executors."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import re
import shlex
from typing import Any

from backend.core.project_checks import (
    project_check_mode_for_files,
    run_project_check,
    summarize_check_output,
)
from backend.core.task_interpreter import infer_task_contract


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]
UnwrapPayload = Callable[[Any], Any]
LLMLoopRunner = Callable[..., Awaitable[tuple[str, list[dict[str, Any]], int, str, list[dict[str, Any]]]]]


@dataclass
class _PlanArgs:
    args: dict[str, Any]


async def run_verify_previous_task(
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Run the closest real verification for a previously unverified task."""
    kind = str(plan_args.get("kind") or "")
    artifact_check = bool(plan_args.get("artifact_check"))
    files = [
        str(item)
        for item in (
            plan_args.get("target_files")
            or plan_args.get("related_files")
            or []
        )
        if str(item or "").strip()
    ]
    if not artifact_check and (
        kind == "code_work" or any(looks_like_code_path(path) for path in files)
    ):
        mode = project_check_mode_for_files(files)
        reply, tool_calls, observations = await run_project_check(
            _PlanArgs({"mode": mode}),
            execute_tool,
        )
        return f"补检查完成：\n{reply}", tool_calls, observations

    if files:
        tool_calls: list[dict[str, Any]] = []
        observations: list[dict[str, Any]] = []
        for path in files[:4]:
            command = f"test -s {shlex.quote(path)}"
            args = {"command": command, "timeout": 10, "label": f"检查文件：{path}"}
            result = await execute_tool("shell_readonly", args)
            tool_calls.append({"name": "shell_readonly", "args": args, "result": result})
            observations.append({"tool": "shell_readonly", "args": args, "result": result})
        return "补检查完成：已确认相关文件是否存在且非空。", tool_calls, observations

    return "我还没找到能检查的文件或命令。", [], []


def looks_like_code_path(path: str) -> bool:
    return bool(re.search(
        r"\.(?:py|ts|tsx|js|jsx|css|html|md|json|yaml|yml|toml|sh)$",
        path,
        re.IGNORECASE,
    )) or path.startswith(("backend/", "frontend/", "src/"))


async def run_code_engineer_task(
    text: str,
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Run one concrete code-engineer task and report evidence."""
    args = {
        "task": str(plan_args.get("task") or text).strip(),
        "target_files": plan_args.get("target_files") or [],
        "max_iterations": int(plan_args.get("max_iterations") or 2),
    }
    observation = await execute_tool("code_engineer", args)
    tool_calls = [{"name": "code_engineer", "args": args, "result": observation}]
    observations = [{"tool": "code_engineer", "args": args, "result": observation}]
    payload = unwrap_tool_payload(observation)
    reply = format_code_engineer_reply(payload)
    return reply, tool_calls, observations


async def run_split_small_task(
    text: str,
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
    run_llm_loop: LLMLoopRunner,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute a failure-recovery task as one constrained next step."""
    kind = str(plan_args.get("kind") or "")
    capabilities = [str(item) for item in (plan_args.get("capabilities") or [])]
    if kind == "code_work" or "code_work" in capabilities:
        original = str(
            plan_args.get("original_objective")
            or plan_args.get("objective")
            or text
        ).strip()
        failures = [str(item) for item in (plan_args.get("failures") or []) if item]
        related_files = [str(item) for item in (plan_args.get("related_files") or []) if item]
        previous_checks = [str(item) for item in (plan_args.get("previous_verification") or []) if item]
        task_lines = [
            "把失败的代码任务拆成一个最小可验证动作，只执行第一步。",
            f"原目标：{original}",
        ]
        if failures:
            task_lines.append(f"上一轮失败点：{'; '.join(failures[:4])}")
        if related_files:
            task_lines.append(f"优先检查这些文件：{'; '.join(related_files[:6])}")
        if previous_checks:
            task_lines.append(f"已有检查：{'; '.join(previous_checks[:4])}")
        task_lines.extend([
            "要求：只做一个最小源码改动；必须产生真实源码变更；改后运行最贴近的检查。",
            "不要写分析报告，不要扩大范围。",
        ])
        return await run_code_engineer_task(
            text,
            {
                "task": "\n".join(task_lines),
                "target_files": plan_args.get("target_files") or [],
                "max_iterations": 1,
            },
            execute_tool=execute_tool,
            unwrap_tool_payload=unwrap_tool_payload,
        )

    # Non-code recovery still benefits from the split intent for progress
    # and compact summary, but lets the regular agent loop choose tools.
    reply, tool_calls, _iterations, _run_id, observations = await run_llm_loop(
        text,
        [],
        "web",
        "",
        task_contract=infer_task_contract(text),
    )
    return reply, tool_calls, observations


def format_code_engineer_reply(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "没改成：代码工具返回了无法识别的结果。"

    files_changed = [
        str(item) for item in (payload.get("files_changed") or [])
        if item
    ]
    verification = payload.get("verification") if isinstance(payload.get("verification"), dict) else {}
    verification_summary = summarize_code_engineer_verification(verification)
    verification_failed = _code_engineer_verification_failed(verification)

    if payload.get("ok") and files_changed and not verification_failed:
        lines = ["改好了。"]
        lines.extend(f"- 改动：{path}" for path in files_changed[:6])
        if verification_summary:
            lines.append(f"- 检查：{verification_summary}")
        return "\n".join(lines)

    reason = human_code_engineer_failure_reason(
        str(payload.get("error") or payload.get("summary") or "").strip()
    )
    if verification_failed and files_changed:
        reason = "代码已改动，但检查没通过"
    lines = [f"没改成：{reason}。"]
    if files_changed:
        lines.append("它报告过文件改动，但任务没有通过；先按上面的卡点处理。")
    if verification_summary:
        lines.append(f"检查结果：{verification_summary}")
    return "\n".join(lines)


def human_code_engineer_failure_reason(reason: str) -> str:
    """Map internal code-engineer failures to user-facing Chinese."""
    text = (reason or "").strip()
    lowered = text.lower()
    if not text:
        return "没有产生真实源码改动"
    if "no edit/write file changes" in lowered or "no real source files were changed" in lowered:
        return "没有产生真实源码改动"
    if "produced no edit" in lowered:
        return "没有产生真实源码改动"
    if "verification passed" in lowered and "no real source" in lowered:
        return "检查跑过了，但没有真实源码变更"
    if "timed out" in lowered or "timeout" in lowered:
        return "代码修改工具超时，任务没有真正改成；需要把目标拆小后重试"
    return text


def summarize_code_engineer_verification(verification: dict[str, Any]) -> str:
    if not verification:
        return ""
    if verification.get("stage") == "skipped_no_changes":
        return "未运行：没有源码改动可检查"
    checks = verification.get("checks") if isinstance(verification.get("checks"), list) else []
    if not checks:
        return "通过" if verification.get("ok") else "未通过"
    parts: list[str] = []
    for check in checks[:3]:
        if not isinstance(check, dict):
            continue
        label = str(check.get("name") or "检查")
        result = check.get("result") if isinstance(check.get("result"), dict) else {}
        ok = bool(result.get("ok"))
        stdout = str(result.get("stdout") or "")
        stderr = str(result.get("stderr") or "")
        summary = summarize_check_output(stdout, stderr)
        parts.append(f"{label} {'通过' if ok else '未通过'}：{summary}")
    return "；".join(parts)


def _code_engineer_verification_failed(verification: dict[str, Any]) -> bool:
    if not verification:
        return False
    if verification.get("stage") == "skipped_no_changes":
        return False
    if verification.get("ok") is False:
        return True
    checks = verification.get("checks") if isinstance(verification.get("checks"), list) else []
    for check in checks:
        if not isinstance(check, dict):
            continue
        if check.get("ok") is False:
            return True
        result = check.get("result") if isinstance(check.get("result"), dict) else {}
        if result.get("ok") is False:
            return True
        returncode = result.get("returncode")
        if isinstance(returncode, int) and returncode != 0:
            return True
    return False
