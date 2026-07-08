"""Append-only failure journal for the execution kernel.

FailureEvent is the first durable signal that a task did not satisfy the user.
It is deliberately small: record the evidence now and classify it against the
current product execution boundary.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Literal


FailureSource = Literal[
    "user_cancel",
    "regenerate",
    "edit_resend",
    "bad_answer",
    "didnt_act",
    "verification_missing",
    "turn_exception",
    "tool_error",
    "no_tool_call",
    "stream_error",
]

FailureSeverity = Literal["low", "medium", "high"]
FailureArea = Literal["commander", "model_router", "tool", "frontend", "memory"]
FailureClass = Literal[
    "no_tool_call",
    "wrong_answer",
    "wrong_doc",
    "model_unavailable",
    "tool_denied",
    "tool_error",
    "stream_broken",
    "ui_misleading",
    "execution_stalled",
    "memory_miss",
    "user_cancel",
]


_SOURCE_DEFAULTS: dict[str, tuple[FailureArea, FailureSeverity]] = {
    "user_cancel": ("frontend", "low"),
    "regenerate": ("commander", "medium"),
    "edit_resend": ("commander", "medium"),
    "bad_answer": ("commander", "medium"),
    "didnt_act": ("commander", "high"),
    "verification_missing": ("commander", "medium"),
    "turn_exception": ("commander", "high"),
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
    failure_class: FailureClass | str = ""
    suspected_owner: str = ""
    verification_command: str = ""
    repair_task: dict[str, str] = field(default_factory=dict)
    regression_test: dict[str, str] = field(default_factory=dict)
    actionable: bool = True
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
    if event.source == "verification_missing":
        return _classification(
            event,
            "execution_stalled",
            "backend/core/task_assessment.py",
            0.86,
            "work produced output but did not leave verification evidence",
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
    if event.source == "turn_exception":
        return _classification(
            event,
            "execution_stalled",
            "backend/core/commander.py",
            0.82,
            "conversation turn crashed before producing a product result",
        )
    if _looks_verification_failed(text):
        return _classification(
            event,
            "execution_stalled",
            "backend/core/task_assessment.py",
            0.82,
            "work produced activity but verification failed or could not confirm completion",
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
            "execution_stalled",
            "backend/core/task_assessment.py",
            0.76,
            "the execution loop progressed without producing user-visible delivery evidence",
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
    if failure_class == "execution_stalled":
        return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_task_assessment.py backend/tests/test_conversations_route.py -q"
    if failure_class == "ui_misleading":
        return "npm run build --prefix frontend"
    return "env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_commander_fallback.py -q"


def repair_task_for_failure(event: FailureEvent, classification: FailureClassification) -> dict[str, str]:
    """Return the smallest explicit repair task for a classified failure.

    This is only a handoff artifact.  It does not schedule hidden work; callers
    can show it, store it, or pass it into the normal execution kernel when a
    user explicitly chooses to fix the failure.
    """
    if not classification.actionable:
        return {}
    objective = _extract_user_goal(event.user_signal) or _trim(event.user_signal, 120)
    verifier = verification_for_failure_class(classification.failure_class)
    return {
        "title": _repair_title(classification.failure_class),
        "target": classification.suspected_owner,
        "instruction": _repair_instruction(
            classification.failure_class,
            objective=objective,
            owner=classification.suspected_owner,
            reason=classification.reason,
        ),
        "verification_command": verifier,
    }


def regression_test_for_failure(classification: FailureClassification) -> dict[str, str]:
    """Return the regression gate that proves the failure class stays fixed."""
    if not classification.actionable:
        return {}
    command = verification_for_failure_class(classification.failure_class)
    return {
        "failure_class": classification.failure_class,
        "target": classification.suspected_owner,
        "command": command,
        "assertion": _regression_assertion(classification.failure_class),
    }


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
    event = FailureEvent(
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
    classification = classify_failure_event(event)
    return replace(
        event,
        failure_class=classification.failure_class,
        suspected_owner=classification.suspected_owner,
        verification_command=verification_for_failure_class(classification.failure_class),
        repair_task=repair_task_for_failure(event, classification),
        regression_test=regression_test_for_failure(classification),
        actionable=classification.actionable,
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


def _looks_verification_failed(text: str) -> bool:
    markers = (
        "verification failed",
        "verification status=failed",
        "检查没通过",
        "验证失败",
        "读回验证没有通过",
        "不能确认",
        "无法确认",
        "no usable verification",
    )
    return any(marker in text for marker in markers)


def _extract_user_goal(signal: str) -> str:
    text = str(signal or "")
    for marker in ("user_goal=", "objective="):
        if marker not in text:
            continue
        value = text.split(marker, 1)[1].split(";", 1)[0].strip()
        if value:
            return _trim(value, 160)
    return ""


def _repair_title(failure_class: str) -> str:
    labels = {
        "no_tool_call": "补上应该执行却没执行的工具闭环",
        "execution_stalled": "补上失败任务的最小验证闭环",
        "stream_broken": "补上流式回复中断回归",
        "model_unavailable": "补上模型不可用的降级路径",
        "tool_denied": "补上工具权限失败边界",
        "tool_error": "补上工具失败回归",
        "memory_miss": "补上记忆召回回归",
        "ui_misleading": "移除或接通误导性前台动作",
        "wrong_doc": "补上本地文档选择回归",
        "wrong_answer": "补上答非所问回归",
    }
    return labels.get(failure_class, "补上失败回归")


def _regression_assertion(failure_class: str) -> str:
    labels = {
        "no_tool_call": "同类执行请求不能只承诺不动手；必须执行工具或明确阻塞。",
        "execution_stalled": "同类任务必须留下完成、阻塞或未验证的可读证据。",
        "stream_broken": "流式中断必须结束前台等待并记录失败事件。",
        "model_unavailable": "模型不可用不能冒充完成，且不能暴露 provider 噪声。",
        "tool_denied": "工具权限失败必须给出用户可理解原因和下一步。",
        "tool_error": "工具失败必须归因到可验证边界，并保留回归证据。",
        "memory_miss": "同类记忆信息必须能写入或召回。",
        "ui_misleading": "前台动作必须接通真实能力，否则不能展示。",
        "wrong_doc": "本地文档选择必须命中用户要的文件。",
        "wrong_answer": "同类反馈必须有复现测试，再做最小修复。",
    }
    return labels.get(failure_class, "同类失败必须有可运行回归证明。")


def _repair_instruction(
    failure_class: str,
    *,
    objective: str,
    owner: str,
    reason: str,
) -> str:
    context = f"失败目标：{objective or '未记录'}。定位文件：{owner}。原因：{reason}"
    if failure_class == "no_tool_call":
        return f"{context}。修复要求：让该类请求必须调用能推进结果的工具，或明确阻塞原因；补一个回归测试防止只承诺不执行。"
    if failure_class == "execution_stalled":
        return f"{context}。修复要求：让失败任务进入 blocked 或 completed_unverified，并保留文件/命令/验证证据；补对应回归测试。"
    if failure_class == "stream_broken":
        return f"{context}。修复要求：流中断必须结束前台等待并记录 FailureEvent；补 SSE 断流回归测试。"
    if failure_class == "model_unavailable":
        return f"{context}。修复要求：模型不可用时隐藏 provider 噪声，给出可重试/切换路径；补路由状态回归测试。"
    if failure_class in {"tool_denied", "tool_error"}:
        return f"{context}。修复要求：工具失败要给用户可理解原因和下一步，不暴露内部噪声；补工具边界回归测试。"
    if failure_class == "memory_miss":
        return f"{context}。修复要求：补记忆写入或召回路径，并用检索回归证明同类信息能找回。"
    if failure_class == "ui_misleading":
        return f"{context}。修复要求：前台动作必须接通真实后端能力，否则隐藏入口；补前端构建或组件回归。"
    if failure_class == "wrong_doc":
        return f"{context}。修复要求：本地文档选择必须命中用户要的文件，并补路径/标题匹配回归。"
    return f"{context}。修复要求：先写一个复现该失败的回归测试，再做最小源码修复。"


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


def _trim(value: str, max_chars: int) -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"
