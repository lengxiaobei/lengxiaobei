"""Public turn-result helpers shared by CLI, HTTP, and future desktop shells."""

from __future__ import annotations

from typing import Any


EMPTY_ASSISTANT_REPLY = (
    "这轮没有拿到可用回复，我不会假装完成。"
    "可以让我重试一次，或把目标拆成一个能直接执行的小动作。"
)


def public_turn_result(
    result: dict[str, Any],
    *,
    default_text: str = EMPTY_ASSISTANT_REPLY,
) -> dict[str, Any]:
    """Return the stable adapter-facing subset of a Commander result.

    Adapters should not each invent their own response contract.  Ordinary chat
    should stay plain, while foreground work can still expose structured task
    metadata when Commander intentionally made it public.
    """
    return {
        "text": result.get("text") or default_text,
        "plan": result.get("plan"),
        "task_contract": result.get("task_contract"),
        "task_assessment": result.get("task_assessment"),
        "task_run": result.get("task_run"),
        "tool_calls": result.get("tool_calls") or [],
        "iterations": result.get("iterations", 0),
        "elapsed_ms": result.get("elapsed_ms", 0),
        "run_id": result.get("run_id", ""),
        "skill_hits": result.get("skill_hits") or [],
    }


def task_metadata_is_hidden(result: dict[str, Any]) -> bool:
    """True when no product task metadata is exposed for this turn."""
    return (
        result.get("task_contract") is None
        and result.get("task_assessment") is None
        and result.get("task_run") is None
    )
