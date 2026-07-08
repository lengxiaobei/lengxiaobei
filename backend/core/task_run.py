"""User-facing task run model for the execution kernel.

This module is the boundary between internal agent machinery and the
product UI.  Internal concepts such as trace IDs, raw tool payloads, and
developer-only IDs may be stored on ``internal`` for debugging, but the normal
frontend contract should consume ``to_public_dict()``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, Literal

from backend.core.execution_kinds import execution_kind_for_plan_intent


TaskRunStatus = Literal[
    "planned",
    "running",
    "answered",
    "completed",
    "completed_unverified",
    "blocked",
    "failed",
    "cancelled",
]


@dataclass(frozen=True)
class TaskArtifact:
    """A concrete user-visible result produced by a task."""

    path: str
    kind: str = "file"
    label: str = ""
    actions: list[str] = field(default_factory=list)
    preview_path: str = ""


@dataclass(frozen=True)
class TaskVerification:
    """Verification evidence for a task result."""

    status: str
    summary: str
    checks: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TaskFailure:
    """Failure explanation that can later become a FailureEvent."""

    layer: str
    category: str
    summary: str
    next_step: str = ""
    evidence: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TaskPresentation:
    """Frontend-ready wording derived from a TaskRun.

    This is intentionally plain-language.  It lets the normal UI render what
    happened without decoding raw evidence keys, tool payloads, or debug-only
    concepts.
    """

    tone: str
    headline: str
    detail: str
    status_label: str
    progress_label: str
    evidence_summary: list[str] = field(default_factory=list)
    artifact_summary: list[str] = field(default_factory=list)
    source_summary: list[str] = field(default_factory=list)
    activity_summary: list[str] = field(default_factory=list)
    primary_action: dict[str, str] | None = None
    next_step: str = ""
    delivery_tone: str = ""


@dataclass(frozen=True)
class TaskRun:
    """Canonical product-facing result for one execution attempt."""

    id: str
    objective: str
    kind: str
    status: TaskRunStatus = "planned"
    session_id: str = ""
    plan: list[str] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    evidence: dict[str, list[str]] = field(default_factory=dict)
    artifacts: list[TaskArtifact] = field(default_factory=list)
    verification: TaskVerification | None = None
    failure: TaskFailure | None = None
    next_actions: list[dict[str, str]] = field(default_factory=list)
    user_result: str = ""
    internal: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        """Return the contract ordinary frontend code should render."""
        return {
            "id": self.id,
            "session_id": self.session_id,
            "objective": self.objective,
            "kind": self.kind,
            "status": self.status,
            "plan": list(self.plan),
            "actions": _public_actions(self.actions),
            "evidence": _public_evidence(self.evidence),
            "artifacts": [_serialize(item) for item in self.artifacts],
            "verification": _public_verification(self.verification),
            "failure": _public_failure(self.failure),
            "next_actions": _public_next_actions(self.next_actions),
            "user_result": self.user_result,
            "presentation": _serialize(task_presentation(self)),
        }

    def to_debug_dict(self) -> dict[str, Any]:
        """Return the public contract plus internal debug-only fields."""
        data = self.to_public_dict()
        data["internal"] = _serialize(self.internal)
        return data


def task_run_from_assessment(
    *,
    run_id: str,
    session_id: str | None,
    objective: str,
    kind: str,
    plan_steps: list[str],
    assessment: Any,
    user_result: str,
    plan_intent: str = "",
    plan_args: dict[str, Any] | None = None,
    internal: dict[str, Any] | None = None,
) -> TaskRun:
    """Build the frontend-safe task result from evidence-based assessment.

    ``TaskAssessment`` is still useful for debugging, but it exposes raw
    evidence categories.  ``TaskRun`` is the product contract: what was
    attempted, what result exists, how it was checked, and what the user can
    do next.
    """

    args = plan_args or {}
    evidence = _augment_evidence_with_plan_artifacts(
        _evidence_dict(_field(assessment, "evidence", {})),
        plan_intent=plan_intent,
        plan_args=args,
    )
    status_raw = str(_field(assessment, "status", "") or "").strip()
    productive = bool(_field(assessment, "productive", False))
    failures = evidence.get("failures", [])
    verification_checks = evidence.get("verification", [])
    artifacts = _task_artifacts(evidence)
    run_status = _task_run_status(status_raw, productive)
    run_kind = _task_run_kind(plan_intent, kind)
    verification = _task_verification(
        status_raw=status_raw,
        run_status=run_status,
        assessment_reason=str(_field(assessment, "reason", "") or ""),
        checks=verification_checks,
        failures=failures,
    )
    failure = _task_failure(
        status_raw=status_raw,
        run_status=run_status,
        assessment_reason=str(_field(assessment, "reason", "") or ""),
        failures=failures,
        checks=verification_checks,
    )
    merged_internal = {
        "plan_intent": plan_intent,
        "plan_args": _serialize(args),
        **(internal or {}),
    }

    return TaskRun(
        id=run_id,
        session_id=session_id or "",
        objective=objective,
        kind=run_kind,
        status=run_status,
        plan=[step for step in plan_steps if str(step or "").strip()],
        actions=_task_actions(evidence),
        evidence=evidence,
        artifacts=artifacts,
        verification=verification,
        failure=failure,
        next_actions=_task_next_actions(
            artifacts=artifacts,
            status=run_status,
            failures=failures,
            verification_checks=verification_checks,
            plan_intent=plan_intent,
            objective=objective,
        ),
        user_result=user_result,
        internal=merged_internal,
    )


def task_presentation(run: TaskRun) -> TaskPresentation:
    """Create the user-facing presentation model for a TaskRun."""
    tone = _presentation_tone(run.status, run.verification, run.failure)
    headline = _presentation_headline(run, tone)
    detail = _presentation_detail(run)
    evidence_summary = _presentation_evidence(run)
    artifact_summary = _presentation_artifacts(run.artifacts)
    source_summary = _presentation_sources(run)
    activity_summary = _presentation_activity(run)
    primary_action = _presentation_primary_action(run)
    next_step = _presentation_next_step(run, primary_action)
    return TaskPresentation(
        tone=tone,
        headline=headline,
        detail=detail,
        status_label=_status_label(run.status, run.verification),
        progress_label=_progress_label(run.status),
        evidence_summary=evidence_summary,
        artifact_summary=artifact_summary,
        source_summary=source_summary,
        activity_summary=activity_summary,
        primary_action=primary_action,
        next_step=next_step,
        delivery_tone=_presentation_delivery_tone(run),
    )


def _serialize(value: Any) -> Any:
    if value is None:
        return None
    if is_dataclass(value):
        return {key: _serialize(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): _serialize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_serialize(item) for item in value]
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
        data["failures"] = [_user_evidence_text(item, "failure") for item in data["failures"]]
    if "verification" in data:
        data["verification"] = [_user_evidence_text(item, "check") for item in data["verification"]]
    return data


def _public_verification(verification: TaskVerification | None) -> dict[str, Any] | None:
    if verification is None:
        return None
    return {
        "status": verification.status,
        "summary": _user_evidence_text(verification.summary, "check"),
        "checks": [_user_evidence_text(item, "check") for item in verification.checks],
    }


def _public_failure(failure: TaskFailure | None) -> dict[str, Any] | None:
    if failure is None:
        return None
    return {
        "layer": failure.layer,
        "category": failure.category,
        "summary": _user_evidence_text(failure.summary, "failure"),
        "next_step": failure.next_step,
        "evidence": [_user_evidence_text(item, "failure") for item in failure.evidence],
    }


def _field(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return _dedupe(str(item).strip() for item in value if str(item or "").strip())


def _user_evidence_text(value: str, tone: str = "failure") -> str:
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


def _evidence_dict(value: Any) -> dict[str, list[str]]:
    keys = (
        "tools_used",
        "files_read",
        "files_changed",
        "commands_run",
        "web_queries",
        "memory_queries",
        "memory_results",
        "browser_actions",
        "artifacts",
        "verification",
        "failures",
    )
    return {key: _string_list(_field(value, key, [])) for key in keys}


def _task_run_status(status: str, productive: bool) -> TaskRunStatus:
    if status == "answered":
        return "answered" if productive else "blocked"
    if status in {"completed", "completed_unverified", "blocked", "failed", "cancelled"}:
        return status  # type: ignore[return-value]
    if status in {"stalled", "incomplete"}:
        return "blocked" if status == "stalled" else "failed"
    if productive:
        return "completed"
    return "blocked"


def _task_run_kind(plan_intent: str, contract_kind: str) -> str:
    return execution_kind_for_plan_intent(plan_intent, contract_kind)


def _task_actions(evidence: dict[str, list[str]]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    if evidence["files_read"]:
        actions.append({"label": f"读取 {len(evidence['files_read'])} 个文件", "status": "done"})
    if evidence["files_changed"]:
        actions.append({"label": f"处理 {len(evidence['files_changed'])} 个文件", "status": "done"})
    if evidence["commands_run"]:
        actions.append({"label": f"运行 {len(evidence['commands_run'])} 项本地检查", "status": "done"})
    if evidence["web_queries"]:
        actions.append({"label": f"完成 {len(evidence['web_queries'])} 次检索", "status": "done"})
    if evidence["memory_queries"]:
        actions.append({"label": f"完成 {len(evidence['memory_queries'])} 次记忆检索", "status": "done"})
    if evidence["browser_actions"]:
        actions.append({"label": f"完成 {len(evidence['browser_actions'])} 次浏览器操作", "status": "done"})
    if evidence["failures"]:
        actions.append({"label": f"发现 {len(evidence['failures'])} 个问题", "status": "failed"})
    return actions


def _task_artifacts(evidence: dict[str, list[str]]) -> list[TaskArtifact]:
    paths = _dedupe([*evidence["artifacts"], *evidence["files_changed"]])
    preview_path = next((path for path in paths if _artifact_kind(path) == "image"), "")
    artifacts: list[TaskArtifact] = []
    for path in paths:
        kind = _artifact_kind(path)
        actions = _artifact_actions(kind)
        artifacts.append(
            TaskArtifact(
                path=path,
                kind=kind,
                label=_artifact_label(kind, path),
                actions=actions,
                preview_path=preview_path if preview_path and path != preview_path and kind != "image" else "",
            )
        )
    return artifacts


def _augment_evidence_with_plan_artifacts(
    evidence: dict[str, list[str]],
    *,
    plan_intent: str,
    plan_args: dict[str, Any],
) -> dict[str, list[str]]:
    if not plan_intent.endswith("_artifact") and "recent_artifact" not in plan_intent:
        return evidence
    artifacts = _dedupe([
        *_artifact_paths_from_plan_args(plan_intent, plan_args),
        *evidence.get("artifacts", []),
    ])
    return {
        **evidence,
        "artifacts": artifacts,
    }


def _artifact_paths_from_plan_args(plan_intent: str, plan_args: dict[str, Any]) -> list[str]:
    candidates: list[Any] = []
    if plan_intent == "open_recent_artifact":
        candidates.extend([
            plan_args.get("target_path"),
            plan_args.get("path"),
            plan_args.get("launcher_path"),
        ])
    elif plan_intent == "install_recent_artifact":
        candidates.extend([
            plan_args.get("path"),
            plan_args.get("launcher_path"),
        ])
    elif plan_intent == "remove_recent_artifact":
        candidates.extend(plan_args.get("delete_targets") or [])
        candidates.extend([
            plan_args.get("path"),
            plan_args.get("launcher_path"),
        ])
    elif plan_intent in {"local_html_artifact", "local_markdown_artifact"}:
        candidates.extend([
            plan_args.get("path"),
            plan_args.get("launcher_path"),
        ])
    return _dedupe(str(item).strip() for item in candidates if str(item or "").strip())


def _artifact_kind(path: str) -> str:
    lower = path.lower()
    if lower.endswith((".html", ".htm")):
        return "html"
    if lower.endswith((".md", ".markdown")):
        return "markdown"
    if lower.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        return "image"
    normalized = lower.replace("\\", "/")
    if normalized.endswith(".command") or normalized.endswith(".app") or ".app/" in normalized:
        return "launcher"
    return "file"


def _artifact_actions(kind: str) -> list[str]:
    if kind == "image":
        return ["preview"]
    if kind == "html":
        return ["open", "install", "remove"]
    if kind in {"markdown", "file", "launcher"}:
        return ["open", "remove"]
    return ["open"]


def _artifact_label(kind: str, path: str) -> str:
    labels = {
        "html": "本地页面",
        "markdown": "本地文档",
        "image": "预览截图",
        "launcher": "桌面入口",
        "file": "本地文件",
    }
    if kind in labels:
        return labels[kind]
    return Path(path).name or "本地产物"


def _task_verification(
    *,
    status_raw: str,
    run_status: TaskRunStatus,
    assessment_reason: str,
    checks: list[str],
    failures: list[str],
) -> TaskVerification | None:
    if run_status == "answered":
        return None
    if checks and failures:
        return TaskVerification(
            status="warning",
            summary=f"完成 {len(checks)} 项检查，但还有 {len(failures)} 个问题。",
            checks=checks,
        )
    if checks:
        return TaskVerification(
            status="passed" if run_status == "completed" else "warning",
            summary=f"已完成 {len(checks)} 项检查。",
            checks=checks,
        )
    if status_raw == "completed_unverified":
        return TaskVerification(
            status="missing",
            summary="已经有进展，但还没有完成可确认的检查。",
            checks=[],
        )
    if run_status in {"blocked", "failed"}:
        return TaskVerification(
            status="failed",
            summary=_user_verification_summary(assessment_reason),
            checks=[],
        )
    return TaskVerification(
        status="not_required",
        summary="这轮不需要额外检查。",
        checks=[],
    )


def _task_failure(
    *,
    status_raw: str,
    run_status: TaskRunStatus,
    assessment_reason: str,
    failures: list[str],
    checks: list[str],
) -> TaskFailure | None:
    if run_status not in {"blocked", "failed"} and not failures:
        if run_status == "completed_unverified":
            return TaskFailure(
                layer="verification",
                category="completed_unverified",
                summary=_user_verification_summary(assessment_reason),
                next_step="补一次读回或检查，确认产物真的可用。",
                evidence=[],
            )
        return None
    if failures:
        return TaskFailure(
            layer="execution",
            category="partial_failure" if run_status == "completed" else (status_raw or "failed"),
            summary=failures[0],
            next_step="按失败点补一次检查或重试对应动作。",
            evidence=failures,
        )
    layer = "verification" if not checks else "execution"
    return TaskFailure(
        layer=layer,
        category=status_raw or run_status,
        summary=_user_verification_summary(assessment_reason),
        next_step="把目标拆成更小一步，重新执行并留下验证记录。",
        evidence=[],
    )


def _user_verification_summary(reason: str) -> str:
    text = str(reason or "").strip()
    lowered = text.lower()
    if "no verification command/result" in lowered or "no usable verification" in lowered:
        return "还没有完成可确认的检查。"
    if (
        "verification failed" in lowered
        or "检查没通过" in text
    ):
        return "检查没通过，不能确认这件事已经办完。"
    if "no created/changed file" in lowered:
        return "没有看到真实文件产物。"
    if "no tool" in lowered:
        return "这轮没有真正执行本地操作。"
    return text or "这轮没有形成可确认的结果。"


def _task_next_actions(
    *,
    artifacts: list[TaskArtifact],
    status: TaskRunStatus,
    failures: list[str],
    verification_checks: list[str],
    plan_intent: str,
    objective: str,
) -> list[dict[str, str]]:
    if status == "answered":
        return []
    if plan_intent == "remove_recent_artifact" and status == "completed":
        return []
    primary = next((item for item in artifacts if item.kind not in {"image", "launcher"}), None)
    launcher = next((item for item in artifacts if item.kind == "launcher"), None)
    image = next((item for item in artifacts if item.kind == "image"), None)
    actions: list[dict[str, str]] = []
    if primary:
        actions.append(_task_next_action("open", "打开", objective, primary.path))
    elif launcher:
        actions.append(_task_next_action("open", "打开", objective, launcher.path))
    if image:
        actions.append(_task_next_action("preview", "看预览", objective, image.path))
    if primary and primary.kind == "html":
        actions.append(_task_next_action("install", "装到桌面", objective, primary.path))
    if primary or launcher:
        actions.append(_task_next_action("remove", "删除", objective, (primary or launcher).path))
    if status != "completed" or failures:
        actions.append(_task_recovery_next_action(
            "verify",
            "补检查",
            objective=objective,
            status=status,
            artifacts=artifacts,
            failures=failures,
            verification_checks=verification_checks,
        ))
    if status in {"blocked", "failed", "completed_unverified"}:
        actions.append(_task_recovery_next_action(
            "split_small",
            "拆小再试",
            objective=objective,
            status=status,
            artifacts=artifacts,
            failures=failures,
            verification_checks=verification_checks,
        ))
    return _dedupe_actions(actions)


def _task_next_action(action_id: str, label: str, objective: str, path: str = "") -> dict[str, str]:
    action = {"id": action_id, "label": label, "prompt": _task_next_action_prompt(action_id, label, objective, path)}
    if path:
        action["path"] = path
    return action


def _task_recovery_next_action(
    action_id: str,
    label: str,
    *,
    objective: str,
    status: TaskRunStatus,
    artifacts: list[TaskArtifact],
    failures: list[str],
    verification_checks: list[str],
) -> dict[str, str]:
    return {
        "id": action_id,
        "label": label,
        "prompt": _task_recovery_next_action_prompt(
            action_id,
            objective=objective,
            status=status,
            artifacts=artifacts,
            failures=failures,
            verification_checks=verification_checks,
        ),
    }


def _task_recovery_next_action_prompt(
    action_id: str,
    *,
    objective: str,
    status: TaskRunStatus,
    artifacts: list[TaskArtifact],
    failures: list[str],
    verification_checks: list[str],
) -> str:
    target = objective or "当前任务"
    related = _dedupe(artifact.path for artifact in artifacts if artifact.path)[:6]
    failure_items = _dedupe(failures)[:4]
    check_items = _dedupe(verification_checks)[:4]
    status_label = _status_label(status, None)
    if action_id == "split_small":
        lines = [
            "把上一次处理拆成一个最小可验证动作，然后只执行第一步。",
            "",
            f"原目标：{target}",
            f"上一轮状态：{status_label}",
        ]
        if failure_items:
            lines.append(f"失败点：{'；'.join(failure_items)}")
        if related:
            lines.append(f"已有改动/相关文件：{'；'.join(related)}")
        if check_items:
            lines.append(f"已有检查：{'；'.join(check_items)}")
        lines.extend([
            "",
            "要求：",
            "- 不要写长报告。",
            "- 只选一个最小动作执行。",
            "- 必须实际执行，并在结果里简短说明查了什么、改了什么或跑了什么。",
            "- 如果还是不能执行，直接说阻塞点。",
        ])
        return "\n".join(lines)

    lines = [
        "补一次检查，确认上一次处理真的可用。",
        "",
        f"原目标：{target}",
        f"上一轮状态：{status_label}",
    ]
    if related:
        lines.append(f"相关文件/产物：{'；'.join(related)}")
    if failure_items:
        lines.append(f"已知问题：{'；'.join(failure_items)}")
    if check_items:
        lines.append(f"已有检查：{'；'.join(check_items)}")
    lines.extend([
        "",
        "要求：",
        "- 必须实际运行检查命令或文件存在性检查。",
        "- 只汇报检查结果，不要写长报告。",
        "- 如果无法检查，直接说缺少什么。",
    ])
    return "\n".join(lines)


def _task_next_action_prompt(action_id: str, label: str, objective: str, path: str = "") -> str:
    target = objective or "当前任务"
    lines = [
        f"继续处理上一次任务：{target}",
        f"下一步：{label}",
    ]
    if path:
        lines.append(f"目标路径：{path}")
    lines.append("直接执行，不要写长解释。")
    return "\n".join(lines)


def _dedupe(items: Any) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _dedupe_actions(actions: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for action in actions:
        key = (action.get("id", ""), action.get("path", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(action)
    return out


def _presentation_tone(
    status: TaskRunStatus,
    verification: TaskVerification | None,
    failure: TaskFailure | None,
) -> str:
    if status == "answered":
        return "ok"
    if status in {"blocked", "failed", "cancelled"}:
        return "error"
    if failure or status == "completed_unverified":
        return "warn"
    if status == "completed" and verification and verification.status == "passed":
        return "ok"
    if status == "completed" and (not verification or verification.status in {"not_required", "passed"}):
        return "ok"
    return "warn"


def _presentation_headline(run: TaskRun, tone: str) -> str:
    if run.status == "answered" or run.kind == "chat":
        return "已回答"
    plan_intent = str((run.internal or {}).get("plan_intent") or "")
    if plan_intent == "direct_shell":
        if tone == "ok":
            return "命令已执行"
        if tone == "warn":
            return "命令结果待确认"
        return "命令没跑通"
    if plan_intent in {"local_file_read", "local_doc_lookup"}:
        if tone == "ok":
            return "文件已读取"
        if tone == "warn":
            return "文件读取待确认"
        return "文件没读到"
    if plan_intent == "project_check":
        if tone == "ok":
            return "项目验证已完成"
        if tone == "warn":
            return "项目验证待确认"
        return "项目验证没跑通"
    if run.kind == "local_artifact":
        label = _primary_artifact_label(run.artifacts)
        delivery_tone = _presentation_delivery_tone(run)
        if delivery_tone == "opened":
            return f"{label}已打开" if tone == "ok" else f"{label}没打开"
        if delivery_tone == "installed":
            return "桌面入口已安装" if tone == "ok" else "桌面入口没装好"
        if delivery_tone == "removed":
            return "本地产物已删除" if tone == "ok" else "本地产物没删干净"
        if tone == "ok":
            return f"{label}已完成"
        if tone == "warn":
            return f"{label}已生成，待确认"
        return f"{label}没完成"
    if run.kind == "code_work":
        if tone == "ok":
            return "代码任务已处理"
        if tone == "warn":
            return "代码任务待确认"
        return "代码任务没跑通"
    if run.kind == "research":
        if tone == "ok":
            return "结果已整理"
        if tone == "warn":
            return "结果待确认"
        return "搜索没跑通"
    if run.kind == "browser_work":
        if tone == "ok":
            return "浏览器动作已完成"
        if tone == "warn":
            return "浏览器动作待确认"
        return "浏览器动作没跑通"
    if tone == "ok":
        return "已完成"
    if tone == "warn":
        return "还差确认"
    return "没跑通"


def _presentation_detail(run: TaskRun) -> str:
    if run.status == "answered" or run.kind == "chat":
        return run.user_result[:120] if run.user_result else ""
    if run.failure:
        return _user_evidence_text(run.failure.summary or run.failure.next_step or "这轮没有形成可用结果。")
    if run.verification and run.verification.status == "not_required" and run.user_result:
        return run.user_result[:120]
    if run.verification:
        return _user_evidence_text(run.verification.summary, "check")
    if run.user_result:
        return run.user_result[:120]
    return run.objective or "任务已有结果。"


def _presentation_evidence(run: TaskRun) -> list[str]:
    evidence = run.evidence or {}
    lines = [
        _count_line(evidence.get("files_changed"), "处理", "个文件"),
        _count_line(evidence.get("files_read"), "读取", "个文件"),
        _count_line(evidence.get("commands_run"), "运行", "项本地检查"),
        _count_line(evidence.get("web_queries"), "检索", "次"),
        _count_line(evidence.get("memory_queries"), "检索记忆", "次"),
        _count_line(evidence.get("browser_actions"), "完成", "次浏览器动作"),
        _count_line(evidence.get("verification"), "完成", "项验证"),
        _count_line(evidence.get("failures"), "发现", "个问题"),
    ]
    action_lines = [
        str(item.get("label") or "").strip()
        for item in run.actions
        if isinstance(item, dict) and str(item.get("label") or "").strip()
    ]
    return _dedupe([*action_lines, *(line for line in lines if line)])


def _presentation_artifacts(artifacts: list[TaskArtifact]) -> list[str]:
    lines = []
    for artifact in artifacts[:4]:
        name = Path(artifact.path).name or artifact.path
        label = artifact.label or _artifact_label(artifact.kind, artifact.path)
        lines.append(f"{label}: {name}")
    return lines


def _presentation_sources(run: TaskRun) -> list[str]:
    evidence = run.evidence or {}
    return _dedupe(evidence.get("web_queries") or [])[:6]


def _presentation_activity(run: TaskRun) -> list[str]:
    evidence = run.evidence or {}
    return _dedupe(evidence.get("browser_actions") or [])[:4]


def _presentation_primary_action(run: TaskRun) -> dict[str, str] | None:
    if run.status == "answered" or run.kind == "chat":
        return None
    actions = run.next_actions
    needs_verification = (
        run.status != "completed"
        or not run.verification
        or run.verification.status in {"missing", "warning", "failed"}
    )
    preferred_order = (
        ("verify", "preview", "open", "install", "remove")
        if needs_verification
        else ("open", "preview", "install", "remove", "verify")
    )
    if needs_verification and not any(action.get("id") == "verify" for action in actions):
        return _task_recovery_next_action(
            "verify",
            "补检查",
            objective=run.objective,
            status=run.status,
            artifacts=run.artifacts,
            failures=run.evidence.get("failures", []),
            verification_checks=run.evidence.get("verification", []),
        )
    for preferred in preferred_order:
        for action in actions:
            if action.get("id") == preferred:
                return dict(action)
    return dict(actions[0]) if actions else None


def _presentation_next_step(run: TaskRun, primary_action: dict[str, str] | None) -> str:
    if run.status == "answered" or run.kind == "chat":
        return ""
    if run.failure and run.failure.next_step:
        return run.failure.next_step
    if run.status == "completed_unverified":
        return "补一次检查，确认结果真的可用。"
    if run.status in {"blocked", "failed", "cancelled"}:
        return "把目标拆成更小一步，重新执行并留下验证记录。"
    label = str((primary_action or {}).get("label") or "").strip()
    return f"{label}。" if label else ""


def _presentation_delivery_tone(run: TaskRun) -> str:
    if run.kind != "local_artifact":
        return ""
    plan_intent = str((run.internal or {}).get("plan_intent") or "")
    if plan_intent == "open_recent_artifact":
        return "opened"
    if plan_intent == "install_recent_artifact":
        return "installed"
    if plan_intent == "remove_recent_artifact":
        return "removed"
    return "created"


def _primary_artifact_label(artifacts: list[TaskArtifact]) -> str:
    primary = next((item for item in artifacts if item.kind not in {"image", "launcher"}), None)
    if primary:
        return primary.label or _artifact_label(primary.kind, primary.path)
    if artifacts:
        return artifacts[0].label or _artifact_label(artifacts[0].kind, artifacts[0].path)
    return "任务"


def _status_label(status: TaskRunStatus, verification: TaskVerification | None) -> str:
    if status == "answered":
        return "已回答"
    if status == "completed" and verification and verification.status == "passed":
        return "已完成并检查"
    if status == "completed":
        return "已完成"
    if status == "completed_unverified":
        return "已执行，待检查"
    if status == "running":
        return "正在执行"
    if status == "planned":
        return "已规划"
    if status == "cancelled":
        return "已取消"
    if status == "blocked":
        return "已卡住"
    return "未完成"


def _progress_label(status: TaskRunStatus) -> str:
    labels: dict[str, str] = {
        "planned": "准备开始",
        "running": "正在处理",
        "answered": "已回答",
        "completed": "处理完成",
        "completed_unverified": "等待检查",
        "blocked": "需要下一步",
        "failed": "执行失败",
        "cancelled": "已取消",
    }
    return labels.get(status, "处理中")


def _count_line(value: Any, prefix: str, suffix: str) -> str:
    count = len(value) if isinstance(value, list) else 0
    return f"{prefix} {count} {suffix}" if count else ""
