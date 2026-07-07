"""Append-only failure journal for the execution kernel.

FailureEvent is the first durable signal that a task did not satisfy the
user.  It is deliberately small: record the evidence now, classify and turn it
into repair tasks later.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal


FailureSource = Literal[
    "user_cancel",
    "regenerate",
    "edit_resend",
    "bad_answer",
    "didnt_act",
    "tool_error",
    "no_tool_call",
    "stream_error",
]

FailureSeverity = Literal["low", "medium", "high"]
FailureArea = Literal["commander", "model_router", "tool", "frontend", "autonomy", "memory"]
FailureClass = Literal[
    "no_tool_call",
    "wrong_answer",
    "wrong_doc",
    "model_unavailable",
    "tool_denied",
    "tool_error",
    "stream_broken",
    "ui_misleading",
    "autonomy_stalled",
    "memory_miss",
    "user_cancel",
]


_SOURCE_DEFAULTS: dict[str, tuple[FailureArea, FailureSeverity]] = {
    "user_cancel": ("frontend", "low"),
    "regenerate": ("commander", "medium"),
    "edit_resend": ("commander", "medium"),
    "bad_answer": ("commander", "medium"),
    "didnt_act": ("commander", "high"),
    "tool_error": ("tool", "medium"),
    "no_tool_call": ("commander", "high"),
    "stream_error": ("frontend", "medium"),
}


@dataclass(frozen=True)
class FailureEvent:
    id: str
    source: FailureSource
    session_id: str
    message_id: str
    user_signal: str
    assistant_text: str
    suspected_area: FailureArea
    severity: FailureSeverity
    created_at: float
    resolved_at: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class FailureClassification:
    failure_id: str
    failure_class: FailureClass
    suspected_owner: str
    confidence: float
    reason: str
    actionable: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class FailureTaskOutcome:
    task_id: str
    failure_class: str
    failure_ids: list[str]
    linked_failure_count: int
    resolution_status: str
    action: str
    target_file: str
    verifiable_by: str
    test_status: str
    detail: str
    branch: str
    sha: str
    elapsed_ms: float
    created_at: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class FailureLearningClassSummary:
    failure_class: str
    status: str
    actionable_events: int
    non_actionable_events: int
    verified_outcomes: int
    attempt_failed_outcomes: int
    stalled_outcomes: int
    open_failure_count: int
    recurrence_count: int
    latest_event_at: float | None
    latest_verified_at: float | None
    owners: list[str]
    failure_ids: list[str]
    covered_failure_ids: list[str]
    recurring_failure_ids: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def classify_failure_source(source: str) -> tuple[FailureArea, FailureSeverity]:
    """Return the first-pass area/severity for a failure source."""
    if source not in _SOURCE_DEFAULTS:
        raise ValueError(f"unknown failure source: {source}")
    return _SOURCE_DEFAULTS[source]


def classify_failure_event(event: FailureEvent) -> FailureClassification:
    """Classify a FailureEvent into the bounded RSI failure taxonomy."""
    text = f"{event.user_signal}\n{event.assistant_text}".lower()

    if event.source == "user_cancel":
        return _classification(
            event,
            "user_cancel",
            "frontend/src/stores/chatStore.ts",
            0.99,
            "user cancelled or interrupted the turn; record signal but do not create repair work",
            actionable=False,
        )
    if event.source in {"didnt_act", "no_tool_call"}:
        return _classification(
            event,
            "no_tool_call",
            "backend/core/commander.py",
            0.9,
            "assistant promised work or the user marked no action, so the commander/tool-call guard should be checked",
        )
    if event.source == "stream_error" or any(word in text for word in ("sse", "stream", "连接中断", "disconnect")):
        return _classification(
            event,
            "stream_broken",
            "frontend/src/api/client.ts",
            0.86,
            "streaming failed or ended without a clean done event",
        )
    if _looks_model_unavailable(text):
        return _classification(
            event,
            "model_unavailable",
            "backend/core/llm/router.py",
            0.88,
            "provider, API key, quota, or auth failure reached the user",
        )
    if event.source == "tool_error":
        if any(word in text for word in ("denied", "not allowed", "permission", "sandbox", "拒绝", "权限")):
            return _classification(
                event,
                "tool_denied",
                "backend/tools/registry.py",
                0.84,
                "tool execution was blocked by policy or permissions",
            )
        return _classification(
            event,
            "tool_error",
            "backend/tools/registry.py",
            0.82,
            "tool execution failed and needs a concrete regression case",
        )
    if any(word in text for word in ("错文档", "读错", "wrong doc", "wrong file")):
        return _classification(
            event,
            "wrong_doc",
            "backend/core/commander.py",
            0.78,
            "the agent likely selected or summarized the wrong local document",
        )
    if any(word in text for word in ("记忆", "memory", "没记住", "没召回")):
        return _classification(
            event,
            "memory_miss",
            "backend/memory/hooks.py",
            0.74,
            "the failure points at memory recall or persistence",
        )
    if any(word in text for word in ("stalled", "空转", "没产物", "无产物")):
        return _classification(
            event,
            "autonomy_stalled",
            "backend/autonomy/loop.py",
            0.76,
            "autonomy attempted work without producing a useful artifact",
        )
    if any(word in text for word in ("按钮", "button", "占位", "soon", "没真支持")):
        return _classification(
            event,
            "ui_misleading",
            "frontend/src/components/Chat/MessageList.tsx",
            0.72,
            "the UI exposed an action that may not map to a working backend path",
        )
    return _classification(
        event,
        "wrong_answer",
        "backend/core/commander.py",
        0.64,
        "the user indicated the answer was unsatisfactory; add a focused regression before changing behavior",
    )


def verification_for_failure_class(failure_class: str) -> str:
    """Return the smallest existing verification command for a class."""
    if failure_class == "no_tool_call":
        return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_unfulfilled_intent_guard.py -q"
    if failure_class == "stream_broken":
        return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_conversations_stream.py -q"
    if failure_class == "model_unavailable":
        return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_llm_router_status.py backend/tests/test_llm_router_config.py -q"
    if failure_class in {"tool_denied", "tool_error"}:
        return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_tool_guardrails.py backend/tests/test_tool_registry_list_files.py -q"
    if failure_class == "memory_miss":
        return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_memory_phase1.py backend/tests/test_memory_routes_helpers.py -q"
    if failure_class == "autonomy_stalled":
        return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_task_runner.py backend/tests/test_task_source.py backend/tests/test_autonomy_v2_api.py -q"
    if failure_class == "ui_misleading":
        return "npm run build"
    return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_commander_fallback.py -q"


def failure_class_from_task_error(error_message: str) -> str:
    """Extract the failure class embedded by FailureEventSource."""
    first = (error_message or "").splitlines()[0] if error_message else ""
    candidate = first.split(":", 1)[0].strip()
    return candidate or "unknown"


def failure_ids_from_task_error(error_message: str) -> list[str]:
    for line in (error_message or "").splitlines():
        if not line.startswith("failure_ids="):
            continue
        raw = line.split("=", 1)[1]
        return [item.strip() for item in raw.split(",") if item.strip()]
    return []


def linked_failure_count_from_task_error(error_message: str) -> int:
    for line in (error_message or "").splitlines():
        if not line.startswith("linked_failure_count="):
            continue
        try:
            return max(0, int(line.split("=", 1)[1].strip()))
        except ValueError:
            return 0
    return len(failure_ids_from_task_error(error_message))


def resolution_status_for_action(action: str) -> str:
    if action == "passed":
        return "verified"
    if action == "reverted":
        return "attempt_failed"
    if action in {"quarantined", "error"}:
        return "stalled"
    return "observed"


def summarize_failure_learning(
    events: list[FailureEvent],
    outcomes: list[FailureTaskOutcome],
) -> dict:
    """Summarize whether failure classes are open, covered, stalled, or regressed."""
    buckets: dict[str, dict] = {}

    def bucket(name: str) -> dict:
        return buckets.setdefault(
            name,
            {
                "failure_class": name,
                "actionable_events": [],
                "non_actionable_events": 0,
                "verified_outcomes": 0,
                "attempt_failed_outcomes": 0,
                "stalled_outcomes": 0,
                "latest_event_at": None,
                "latest_verified_at": None,
                "owners": set(),
                "covered_failure_ids": set(),
            },
        )

    for event in events:
        classification = classify_failure_event(event)
        data = bucket(classification.failure_class)
        data["latest_event_at"] = max(
            data["latest_event_at"] or 0.0,
            event.created_at or 0.0,
        )
        if classification.suspected_owner:
            data["owners"].add(classification.suspected_owner)
        if classification.actionable:
            data["actionable_events"].append(event)
        else:
            data["non_actionable_events"] += 1

    for outcome in outcomes:
        data = bucket(outcome.failure_class)
        if outcome.target_file:
            data["owners"].add(outcome.target_file)
        if outcome.resolution_status == "verified":
            data["verified_outcomes"] += 1
            data["latest_verified_at"] = max(
                data["latest_verified_at"] or 0.0,
                outcome.created_at or 0.0,
            )
            data["covered_failure_ids"].update(outcome.failure_ids)
        elif outcome.resolution_status == "attempt_failed":
            data["attempt_failed_outcomes"] += 1
        elif outcome.resolution_status == "stalled":
            data["stalled_outcomes"] += 1

    summaries: list[FailureLearningClassSummary] = []
    for data in buckets.values():
        actionable_events = data["actionable_events"]
        failure_ids = [event.id for event in actionable_events if event.id]
        covered_ids = set(data["covered_failure_ids"])
        latest_verified_at = data["latest_verified_at"]
        recurring_ids = [
            event.id for event in actionable_events
            if latest_verified_at
            and event.id not in covered_ids
            and (event.created_at or 0.0) > latest_verified_at
        ]
        open_ids = [failure_id for failure_id in failure_ids if failure_id not in covered_ids]
        status = _learning_status(
            actionable_count=len(actionable_events),
            open_count=len(open_ids),
            recurrence_count=len(recurring_ids),
            verified_count=data["verified_outcomes"],
            stalled_count=data["stalled_outcomes"],
        )
        summaries.append(
            FailureLearningClassSummary(
                failure_class=data["failure_class"],
                status=status,
                actionable_events=len(actionable_events),
                non_actionable_events=data["non_actionable_events"],
                verified_outcomes=data["verified_outcomes"],
                attempt_failed_outcomes=data["attempt_failed_outcomes"],
                stalled_outcomes=data["stalled_outcomes"],
                open_failure_count=len(open_ids),
                recurrence_count=len(recurring_ids),
                latest_event_at=data["latest_event_at"],
                latest_verified_at=latest_verified_at,
                owners=sorted(data["owners"]),
                failure_ids=failure_ids[-20:],
                covered_failure_ids=sorted(covered_ids)[-20:],
                recurring_failure_ids=recurring_ids[-20:],
            )
        )

    priority = {"regressed": 0, "stalled": 1, "open": 2, "partially_covered": 3, "covered": 4, "observed": 5}
    summaries.sort(key=lambda item: (priority.get(item.status, 9), item.failure_class))
    return {
        "status": "ok",
        "classes": [item.to_dict() for item in summaries],
        "totals": {
            "failure_classes": len(summaries),
            "actionable_events": sum(item.actionable_events for item in summaries),
            "open_failures": sum(item.open_failure_count for item in summaries),
            "recurrences": sum(item.recurrence_count for item in summaries),
            "verified_outcomes": sum(item.verified_outcomes for item in summaries),
            "stalled_outcomes": sum(item.stalled_outcomes for item in summaries),
        },
    }


def _learning_status(
    *,
    actionable_count: int,
    open_count: int,
    recurrence_count: int,
    verified_count: int,
    stalled_count: int,
) -> str:
    if actionable_count <= 0:
        return "observed"
    if recurrence_count > 0:
        return "regressed"
    if stalled_count > 0 and verified_count <= 0:
        return "stalled"
    if verified_count > 0 and open_count <= 0:
        return "covered"
    if verified_count > 0:
        return "partially_covered"
    return "open"


def make_failure_event(
    *,
    source: str,
    session_id: str = "",
    message_id: str = "",
    user_signal: str = "",
    assistant_text: str = "",
    created_at: float | None = None,
) -> FailureEvent:
    suspected_area, severity = classify_failure_source(source)
    return FailureEvent(
        id=f"fail_{uuid.uuid4().hex}",
        source=source,  # type: ignore[arg-type]
        session_id=_trim(session_id, 200),
        message_id=_trim(message_id, 200),
        user_signal=_trim(user_signal or source, 200),
        assistant_text=_trim(assistant_text, 4000),
        suspected_area=suspected_area,
        severity=severity,
        created_at=created_at if created_at is not None else time.time(),
        resolved_at=None,
    )


def _classification(
    event: FailureEvent,
    failure_class: FailureClass,
    owner: str,
    confidence: float,
    reason: str,
    *,
    actionable: bool = True,
) -> FailureClassification:
    return FailureClassification(
        failure_id=event.id,
        failure_class=failure_class,
        suspected_owner=owner,
        confidence=confidence,
        reason=reason,
        actionable=actionable,
    )


def _looks_model_unavailable(text: str) -> bool:
    markers = (
        "api key",
        "no api key",
        "401",
        "403",
        "429",
        "quota",
        "provider",
        "unauthorized",
        "rate limit",
        "模型",
        "key",
        "额度",
        "无可用",
        "未配置",
    )
    return any(marker in text for marker in markers)


class FailureEventJournal:
    """Append-only JSONL storage for user-visible failures."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def append(
        self,
        *,
        source: str,
        session_id: str = "",
        message_id: str = "",
        user_signal: str = "",
        assistant_text: str = "",
    ) -> FailureEvent:
        event = make_failure_event(
            source=source,
            session_id=session_id,
            message_id=message_id,
            user_signal=user_signal,
            assistant_text=assistant_text,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
        return event

    def recent(self, limit: int = 50) -> list[FailureEvent]:
        if limit <= 0 or not self.path.exists():
            return []
        items: list[FailureEvent] = []
        for line in self.path.read_text(encoding="utf-8").splitlines()[-limit:]:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
                items.append(FailureEvent(**payload))
            except (TypeError, json.JSONDecodeError):
                continue
        return items


class FailureTaskOutcomeJournal:
    """Append-only evidence for FailureEvent-sourced MicroTask outcomes."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def append(
        self,
        *,
        task_id: str,
        failure_class: str,
        failure_ids: list[str] | None = None,
        linked_failure_count: int = 0,
        action: str,
        target_file: str,
        verifiable_by: str,
        test_status: str = "",
        detail: str = "",
        branch: str = "",
        sha: str = "",
        elapsed_ms: float = 0.0,
    ) -> FailureTaskOutcome:
        outcome = FailureTaskOutcome(
            task_id=_trim(task_id, 200),
            failure_class=_trim(failure_class, 100),
            failure_ids=[_trim(item, 200) for item in (failure_ids or [])[:100]],
            linked_failure_count=max(0, int(linked_failure_count or 0)),
            resolution_status=resolution_status_for_action(action),
            action=_trim(action, 80),
            target_file=_trim(target_file, 500),
            verifiable_by=_trim(verifiable_by, 1000),
            test_status=_trim(test_status, 80),
            detail=_trim(detail, 2000),
            branch=_trim(branch, 300),
            sha=_trim(sha, 80),
            elapsed_ms=float(elapsed_ms or 0.0),
            created_at=time.time(),
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(outcome.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
        return outcome

    def recent(self, limit: int = 50) -> list[FailureTaskOutcome]:
        if limit <= 0 or not self.path.exists():
            return []
        items: list[FailureTaskOutcome] = []
        for line in self.path.read_text(encoding="utf-8").splitlines()[-limit:]:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
                payload.setdefault("failure_ids", [])
                payload.setdefault("linked_failure_count", len(payload["failure_ids"]))
                items.append(FailureTaskOutcome(**payload))
            except (TypeError, json.JSONDecodeError):
                continue
        return items


def _trim(value: str, max_chars: int) -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"
