"""Task contracts for the foreground agent loop.

The contract is a small, deterministic description of what kind of
work the user is asking for.  It is not a hard-coded task list; it is
the bridge between free-form chat and general capabilities such as web
research, local file work, code work, browser work, and verification.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class TaskContract:
    """The execution contract inferred from a user message."""

    objective: str
    kind: str = "chat"
    capabilities: list[str] = field(default_factory=list)
    requires_tools: bool = False
    artifact_expected: bool = False
    verification_required: bool = False
    browser_expected: bool = False
    acceptance_checks: list[str] = field(default_factory=list)
    preferred_tools: list[str] = field(default_factory=list)
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def infer_task_contract(text: str) -> TaskContract:
    """Compatibility wrapper for task interpretation."""

    from backend.core.task_interpreter import infer_task_contract as _infer

    return _infer(text)


def format_task_contract_for_prompt(contract: TaskContract | None) -> str:
    """Render the current contract as compact model-facing instructions."""

    if not contract:
        return ""
    lines = [
        "## 本轮任务契约",
        f"- 目标: {contract.objective}",
        f"- 类型: {contract.kind}",
        f"- 能力: {', '.join(contract.capabilities)}",
        f"- 必须调用工具: {'是' if contract.requires_tools else '否'}",
        f"- 需要产物: {'是' if contract.artifact_expected else '否'}",
        f"- 需要验证: {'是' if contract.verification_required else '否'}",
    ]
    if contract.preferred_tools:
        lines.append(f"- 优先工具: {', '.join(contract.preferred_tools)}")
    if contract.acceptance_checks:
        lines.append("- 验收条件:")
        lines.extend(f"  - {item}" for item in contract.acceptance_checks)
    if contract.requires_tools:
        lines.append(
            "- 如果你无法执行，直接说明阻塞原因；不要用“我来处理/稍等”结束回合。"
        )
    return "\n".join(lines)
