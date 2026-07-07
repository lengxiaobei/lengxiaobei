"""Public turn-result helpers shared by CLI, HTTP, and future desktop shells."""

from __future__ import annotations

from typing import Any


EMPTY_ASSISTANT_REPLY = (
    "我这次没拿到可用回复。"
    "可以直接重试；如果还不行，就把目标缩成一个更小的动作。"
)

def public_turn_result(
    result: dict[str, Any],
    *,
    default_text: str = EMPTY_ASSISTANT_REPLY,
) -> dict[str, Any]:
    """Return the stable adapter-facing subset of a Commander result.

    Adapters should not each invent their own response contract.  Ordinary chat
    should stay plain, while foreground work exposes the product-facing
    ``task_run`` contract instead of legacy contracts, assessments, or raw tool
    call traces.
    """
    hide_task_surface = _is_inline_answer_result(result)
    return {
        "text": result.get("text") or default_text,
        "plan": result.get("plan"),
        "task_contract": None,
        "task_assessment": None,
        "task_run": None if hide_task_surface else result.get("task_run"),
        "tool_calls": [],
        "iterations": result.get("iterations", 0),
        "elapsed_ms": result.get("elapsed_ms", 0),
        "run_id": result.get("run_id", ""),
    }


def _is_inline_answer_result(result: dict[str, Any]) -> bool:
    plan = result.get("plan")
    if not isinstance(plan, dict):
        return False
    if str(plan.get("intent") or "") == "fast_research":
        return True
    args = plan.get("args") if isinstance(plan.get("args"), dict) else {}
    capabilities = args.get("capabilities") if isinstance(args, dict) else None
    return isinstance(capabilities, list) and "weather_lookup" in capabilities
