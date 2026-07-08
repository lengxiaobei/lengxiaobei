"""Assess task completion from tool evidence."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from backend.core.task_contract import TaskContract


@dataclass
class TaskEvidence:
    """Evidence collected from actual tool observations."""

    tools_used: list[str] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)
    files_changed: list[str] = field(default_factory=list)
    commands_run: list[str] = field(default_factory=list)
    web_queries: list[str] = field(default_factory=list)
    memory_queries: list[str] = field(default_factory=list)
    memory_results: list[str] = field(default_factory=list)
    browser_actions: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    verification: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskAssessment:
    """Outcome assessment based on evidence, not model self-report."""

    status: str
    productive: bool
    reason: str
    evidence: TaskEvidence

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence"] = self.evidence.as_dict()
        return data


_VERIFY_COMMAND_HINT_RE = re.compile(
    r"\b(?:pytest|npm\s+run|make\s+check|make\s+test|compileall|check_python_syntax|"
    r"tsc|ruff|eslint|vitest|playwright|curl|test\s+-s|wc\s+-c|"
    r"wc\s+-l|git\s+ls-files|read_text|path\.stat)\b",
    re.IGNORECASE,
)


def assess_task_result(
    contract: TaskContract,
    tool_observations: list[dict[str, Any]],
    final_reply: str = "",
) -> TaskAssessment:
    """Assess whether the turn produced real work."""

    evidence = collect_task_evidence(tool_observations)

    if contract.requires_tools and not evidence.tools_used:
        return TaskAssessment(
            status="stalled",
            productive=False,
            reason="task required tools but no tool was executed",
            evidence=evidence,
        )

    if _reply_indicates_blocked(final_reply):
        return TaskAssessment(
            status="blocked",
            productive=False,
            reason="final reply indicates the loop stalled or hit repeated tool calls",
            evidence=evidence,
        )

    if evidence.failures and not _has_successful_progress(evidence):
        return TaskAssessment(
            status="blocked",
            productive=False,
            reason="all observed tool activity failed or produced no usable progress",
            evidence=evidence,
        )

    if evidence.failures and contract.verification_required and not evidence.verification:
        return TaskAssessment(
            status="blocked",
            productive=bool(evidence.tools_used),
            reason="检查没通过，不能确认任务已经完成",
            evidence=evidence,
        )

    if contract.artifact_expected and not evidence.artifacts:
        return TaskAssessment(
            status="incomplete",
            productive=bool(evidence.tools_used),
            reason="artifact was expected but no created/changed file was observed",
            evidence=evidence,
        )

    if contract.verification_required and not evidence.verification:
        return TaskAssessment(
            status="completed_unverified",
            productive=bool(evidence.tools_used),
            reason="work progressed but no verification command/result was observed",
            evidence=evidence,
        )

    if contract.browser_expected and not evidence.browser_actions:
        return TaskAssessment(
            status="incomplete",
            productive=bool(evidence.tools_used),
            reason="browser action was expected but not observed",
            evidence=evidence,
        )

    if evidence.tools_used:
        return TaskAssessment(
            status="completed",
            productive=True,
            reason="work completed",
            evidence=evidence,
        )

    return TaskAssessment(
        status="answered",
        productive=bool((final_reply or "").strip()),
        reason="direct answer completed",
        evidence=evidence,
    )


def collect_task_evidence(tool_observations: list[dict[str, Any]]) -> TaskEvidence:
    """Collect user-visible work evidence from tool observations."""

    evidence = TaskEvidence()
    for obs in tool_observations or []:
        tool = str(obs.get("tool") or "")
        args = obs.get("args") if isinstance(obs.get("args"), dict) else {}
        result = _unwrap_result(obs.get("result"))
        ok = _result_ok(result)
        if tool:
            evidence.tools_used.append(tool)
        if not ok:
            evidence.failures.append(_failure_text(tool, result))

        path = _extract_path(args, result)
        command = _extract_command(args, result)

        if tool in {"filesystem_read", "code_search", "list_files"}:
            if path:
                evidence.files_read.append(path)
        if tool in {"filesystem_write", "filesystem_append", "filesystem_edit", "filesystem_delete"}:
            if path:
                evidence.files_changed.append(path)
                if ok and tool != "filesystem_delete":
                    evidence.artifacts.append(path)
        if tool == "code_engineer":
            changed_files = _extract_code_engineer_files(result)
            for item in changed_files:
                evidence.files_changed.append(item)
                evidence.artifacts.append(item)
            if changed_files and _code_engineer_verification_failed(result):
                evidence.failures.append("代码任务改动后检查没通过")
            elif ok:
                evidence.verification.append("code_engineer completed")
        if tool in {"shell_readonly", "shell_exec"} and command:
            evidence.commands_run.append(command)
            if ok and _VERIFY_COMMAND_HINT_RE.search(command):
                evidence.verification.append(command)
        if tool == "web_search":
            query = str(args.get("query") or "")
            if query:
                evidence.web_queries.append(query)
            if ok:
                evidence.verification.append(f"web_search:{query[:80]}")
        if tool == "memory_search":
            query = str(args.get("query") or "")
            if query:
                evidence.memory_queries.append(query)
            evidence.memory_results.extend(_extract_memory_result_summaries(result))
        if tool in {"web_fetch", "browser_fetch_text"}:
            url = str(args.get("url") or "")
            if url:
                evidence.web_queries.append(url)
                if ok:
                    evidence.verification.append(f"{tool}:{url[:80]}")
        if tool in {"browser", "browser_open", "browser_search", "browser_fetch_text", "browser_screenshot"}:
            label = str(args.get("query") or args.get("url") or path or tool)
            if ok:
                evidence.browser_actions.append(label)
                result_url = str(result.get("url") or "") if isinstance(result, dict) else ""
                if result_url:
                    evidence.web_queries.append(result_url)
            if ok and tool in {"browser_fetch_text", "browser_screenshot"}:
                evidence.verification.append(f"{tool}:{label[:80]}")
            if ok and tool == "browser_screenshot" and path:
                evidence.files_changed.append(path)
                evidence.artifacts.append(path)

    evidence.tools_used = _dedupe(evidence.tools_used)
    evidence.files_read = _dedupe(evidence.files_read)
    evidence.files_changed = _dedupe(evidence.files_changed)
    evidence.commands_run = _dedupe(evidence.commands_run)
    evidence.web_queries = _dedupe(evidence.web_queries)
    evidence.memory_queries = _dedupe(evidence.memory_queries)
    evidence.memory_results = _dedupe(evidence.memory_results)
    evidence.browser_actions = _dedupe(evidence.browser_actions)
    evidence.artifacts = _dedupe(evidence.artifacts)
    evidence.verification = _dedupe(evidence.verification)
    evidence.failures = _dedupe(evidence.failures)
    return evidence


def _unwrap_result(result: Any) -> Any:
    if isinstance(result, dict) and "result" in result and (
        "tool" in result or "elapsed_ms" in result or "ok" in result
    ):
        return result.get("result")
    return result


def _result_ok(result: Any) -> bool:
    if not isinstance(result, dict):
        return True
    returncode = result.get("returncode")
    if isinstance(returncode, int) and returncode != 0:
        return False
    if result.get("error"):
        return False
    if result.get("ok") is False:
        return False
    status = str(result.get("status") or "").lower()
    return status not in {"error", "failed", "failure", "not_found", "unavailable"}


def _failure_text(tool: str, result: Any) -> str:
    if isinstance(result, dict):
        detail = str(result.get("error") or result.get("status") or "failed")
        if tool == "code_engineer":
            return _code_engineer_failure_text(detail)
        return f"{tool}: {detail}"
    return f"{tool}: failed"


def _extract_memory_result_summaries(result: Any) -> list[str]:
    if not isinstance(result, list):
        return []
    summaries: list[str] = []
    for item in result:
        if not isinstance(item, dict):
            continue
        summary = str(item.get("summary") or item.get("content") or item.get("text") or "").strip()
        if summary:
            summaries.append(summary[:180])
    return summaries


def _code_engineer_failure_text(detail: str) -> str:
    lowered = detail.lower()
    if "no edit/write file changes" in lowered or "no real source" in lowered or "produced no edit" in lowered:
        return "代码任务没有产生真实源码改动"
    if "self-report artifacts" in lowered:
        return "代码任务只尝试写自我报告，没有形成源码改动"
    if "timed out" in lowered or "timeout" in lowered:
        return "代码修改工具超时，任务没有真正改成"
    if "test" in lowered or "pytest" in lowered or "check" in lowered or "failed" in lowered:
        return "代码任务改动后检查没通过"
    return f"代码任务没有跑通：{detail}"


def _extract_path(args: dict[str, Any], result: Any) -> str:
    for source in (args, result if isinstance(result, dict) else {}):
        for key in ("path", "file", "target", "output", "output_path"):
            value = source.get(key)
            if value:
                return str(value)
    return ""


def _extract_command(args: dict[str, Any], result: Any) -> str:
    command = args.get("command")
    if isinstance(command, list):
        return " ".join(str(part) for part in command)
    if command:
        return str(command)
    if isinstance(result, dict) and result.get("command"):
        return str(result["command"])
    return ""


def _extract_code_engineer_files(result: Any) -> list[str]:
    if not isinstance(result, dict):
        return []
    candidates: list[str] = []
    for key in ("files_changed", "modified_files", "created_files"):
        value = result.get(key)
        if isinstance(value, list):
            candidates.extend(str(item) for item in value if item)
    for item in result.get("execution_log") or []:
        if isinstance(item, dict):
            path = item.get("file") or item.get("path")
            if path:
                candidates.append(str(path))
    for iteration in result.get("iterations") or []:
        if not isinstance(iteration, dict):
            continue
        for item in iteration.get("execution") or []:
            if not isinstance(item, dict):
                continue
            if item.get("action") not in {"edit", "write"}:
                continue
            if item.get("ok") is not True:
                continue
            path = item.get("file") or item.get("path")
            if path:
                candidates.append(str(path))
    return _dedupe([
        item for item in candidates
        if not _is_self_report_artifact(item)
    ])


def _code_engineer_verification_failed(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    verification = result.get("verification")
    if not isinstance(verification, dict):
        return False
    if verification.get("stage") == "skipped_no_changes":
        return False
    if verification.get("ok") is False:
        return True
    checks = verification.get("checks")
    if not isinstance(checks, list):
        return False
    for check in checks:
        if not isinstance(check, dict):
            continue
        if check.get("ok") is False:
            return True
        check_result = check.get("result")
        if isinstance(check_result, dict) and not _result_ok(check_result):
            return True
    return False


def _is_self_report_artifact(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    report_names = (
        "code_snapshot.md",
        "capability_analysis.md",
        "reflection_hypotheses.md",
        "audit.jsonl",
        "state.json",
    )
    if any(normalized.endswith(name) for name in report_names):
        return True
    return "/data/autonomy/" in f"/{normalized}"


def _has_successful_progress(evidence: TaskEvidence) -> bool:
    return bool(
        evidence.files_changed
        or evidence.artifacts
        or evidence.verification
        or evidence.web_queries
        or evidence.browser_actions
    )


def _reply_indicates_blocked(text: str) -> bool:
    if not text:
        return False
    markers = (
        "工具调用陷入重复",
        "模型未能收敛",
        "被标记为 stalled",
        "任务被标记为 stalled",
        "这轮没有真正动手",
        "没有真正执行",
        "这轮卡在重复动作上",
        "这轮卡在同一个动作上",
        "没有把结果综合成最终答案",
        "没有把结果收成一句可交付的结论",
    )
    return any(marker in text for marker in markers)


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        value = str(item).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out
