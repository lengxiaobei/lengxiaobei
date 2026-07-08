"""Public projection helpers for TaskRun.

This module owns the normal frontend-safe shape.  ``task_run.py`` owns the
model and construction rules; this file decides which fields are allowed to
leave that boundary.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any


def public_task_run_dict(run: Any, presentation: Any) -> dict[str, Any]:
    """Return the TaskRun contract ordinary frontend code should render."""
    return {
        "id": run.id,
        "session_id": run.session_id,
        "objective": run.objective,
        "kind": run.kind,
        "status": run.status,
        "plan": list(run.plan),
        "actions": _public_actions(run.actions),
        "evidence": _public_evidence(run.evidence),
        "artifacts": [serialize_value(item) for item in run.artifacts],
        "verification": _public_verification(run.verification),
        "failure": _public_failure(run.failure),
        "next_actions": _public_next_actions(run.next_actions),
        "user_result": run.user_result,
        "presentation": serialize_value(presentation),
    }


def debug_task_run_dict(run: Any, presentation: Any) -> dict[str, Any]:
    """Return the public contract plus explicit debug-only fields."""
    data = public_task_run_dict(run, presentation)
    data["internal"] = serialize_value(run.internal)
    return data


def serialize_value(value: Any) -> Any:
    if value is None:
        return None
    if is_dataclass(value):
        return {key: serialize_value(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): serialize_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [serialize_value(item) for item in value]
    return value


def _public_actions(actions: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        projected
        for item in actions
        if (projected := _public_action(item)).get("label")
    ]


def _public_action(action: Any) -> dict[str, str]:
    """Project action rows to the product contract.

    Actions may be assembled near tool execution, where callers can accidentally
    attach raw payloads.  The public UI only needs what happened and whether it
    completed.
    """
    if not isinstance(action, dict):
        return {"label": str(action or "").strip(), "status": ""}
    return {
        "label": str(action.get("label") or "").strip(),
        "status": str(action.get("status") or "").strip(),
    }


def _public_next_action(action: Any) -> dict[str, str]:
    if not isinstance(action, dict):
        return {"id": "", "label": str(action or "").strip(), "path": ""}
    allowed = ("id", "label", "path", "prompt")
    return {
        key: str(action.get(key) or "").strip()
        for key in allowed
        if str(action.get(key) or "").strip()
    }


def _public_next_actions(actions: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        projected
        for item in actions
        if (projected := _public_next_action(item)).get("id") or projected.get("label")
    ]


def _public_evidence(evidence: dict[str, list[str]]) -> dict[str, list[str]]:
    data = {key: list(values) for key, values in evidence.items() if key != "tools_used"}
    if "failures" in data:
        data["failures"] = [user_evidence_text(item, "failure") for item in data["failures"]]
    if "verification" in data:
        data["verification"] = [user_evidence_text(item, "check") for item in data["verification"]]
    return data


def _public_verification(verification: Any | None) -> dict[str, Any] | None:
    if verification is None:
        return None
    return {
        "status": verification.status,
        "summary": user_evidence_text(verification.summary, "check"),
        "checks": [user_evidence_text(item, "check") for item in verification.checks],
    }


def _public_failure(failure: Any | None) -> dict[str, Any] | None:
    if failure is None:
        return None
    return {
        "layer": failure.layer,
        "category": failure.category,
        "summary": user_evidence_text(failure.summary, "failure"),
        "next_step": failure.next_step,
        "evidence": [user_evidence_text(item, "failure") for item in failure.evidence],
    }


def user_evidence_text(value: str, tone: str = "failure") -> str:
    text = str(value or "").strip()
    lower = text.lower()
    if not text:
        return "检查没有返回结果。" if tone == "check" else "没有拿到可用结果。"
    if (
        "no edit/write file changes" in lower
        or "no real source files were changed" in lower
        or "produced no edit/write file changes" in lower
    ):
        return "代码任务没有产生真实源码改动"
    if "skipped_no_changes" in lower:
        return "未运行检查：没有源码改动可检查"
    if (
        "self-report" in lower
        or "audit.jsonl" in lower
        or "code_snapshot.md" in lower
        or "state.json" in lower
    ):
        return "代码任务只尝试写自我报告，没有形成源码改动"
    if "verification failed" in lower or "check failed" in lower:
        return "自动检查没有通过，还不能确认任务完成"
    if "code_engineer" in lower:
        if tone == "check" and ("completed" in lower or "passed" in lower):
            return "代码检查已完成"
        return "代码任务没有跑通"
    if "shell_exec" in lower or "shell_readonly" in lower:
        return "本地命令没有执行成功"
    if "filesystem_" in lower:
        return "本地文件操作没有成功"
    if "web_search" in lower or "web_fetch" in lower or "browser_fetch_text" in lower:
        return "资料检索没有成功"
    if "browser_" in lower:
        return "浏览器操作没有成功"
    if "tool_call" in lower or "tool calls" in lower:
        return "执行步骤没有跑通"
    if "timeout" in lower or "timed out" in lower:
        return "等待时间太长，结果没有返回。"
    if "permission" in lower or "forbidden" in lower or "unauthorized" in lower:
        return "权限不足，动作没有执行成功。"
    if "not found" in lower or "404" in lower:
        return "目标内容没有找到。"
    if text.startswith("/Users/") or "\\n" in text or "{" in text or len(text) > 90:
        return "检查细节已记录。" if tone == "check" else "这一步没有产出可用结果，细节已记录。"
    return text
