"""Failure-pattern helpers for the chat loop.

This module is deliberately narrow: it detects repeated tool failures and
returns a structured reflection record. It does not create skills, goals, or
background autonomy work.
"""

from __future__ import annotations

from typing import Any, Callable


def check_repeated_failures(
    memory: Any,
    failures: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Check recent memory for repeated failure patterns."""
    if not failures or not memory:
        return None

    for obs in failures:
        tool_name = obs.get("tool", "")
        result = obs.get("result", {})
        error = result.get("error", "") if isinstance(result, dict) else ""
        if not tool_name or not error:
            continue

        try:
            recent = memory.search(f"error {tool_name}", limit=10, node_types=["micro_reflection"])
        except Exception:
            continue

        match_count = 0
        for node in recent:
            meta = node.get("metadata", {})
            if meta.get("tool") == tool_name and not meta.get("ok"):
                match_count += 1

        if match_count >= 2:
            return {
                "tool": tool_name,
                "error_type": error[:100],
                "count": match_count + 1,
                "fix_steps": [],
            }

    return None


async def post_interaction_reflect(
    memory: Any,
    logger: Any,
    tool_observations: list[dict[str, Any]],
    *,
    is_tool_failure: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    """Record post-interaction evidence without generating legacy skills."""
    if not tool_observations:
        return {"skipped": True, "reason": "no tool observations"}

    failures = [obs for obs in tool_observations if is_tool_failure(obs)]
    successes = [obs for obs in tool_observations if not is_tool_failure(obs)]

    if not failures and len(successes) <= 1:
        return {"skipped": True, "reason": "trivial success"}

    repeated = check_repeated_failures(memory, failures)
    if repeated:
        logger.info("repeated failure pattern detected: %s", repeated)
        return {
            "skipped": True,
            "reason": "repeated failure recorded; no automatic skill generation",
            "pattern": repeated,
        }
    if failures:
        return {"skipped": True, "reason": "tool failure recorded; no automatic skill generation"}
    if len(successes) > 2:
        return {"skipped": True, "reason": "multi-tool success recorded; no automatic skill generation"}
    return {"ok": True}
