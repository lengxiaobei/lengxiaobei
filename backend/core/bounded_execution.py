"""Bounded foreground plan execution.

This module keeps the Commander focused on the conversation lifecycle.  It
owns the deterministic / direct / fixed-tool branches that do not need the
multi-turn LLM loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.core.deterministic_replies import DETERMINISTIC_INTENTS
from backend.core.direct_turns import DIRECT_TURN_INTENTS, run_direct_turn
from backend.core.fast_research import run_fast_research
from backend.core.intent_router import TaskPlan
from backend.core.project_checks import run_project_check


@dataclass(frozen=True)
class BoundedExecutionResult:
    reply: str
    tool_calls: list[dict[str, Any]]
    tool_observations: list[dict[str, Any]]
    observation: Any | None = None
    iterations: int = 0
    run_id: str = ""


async def run_bounded_plan(
    runner: Any,
    *,
    text: str,
    plan: TaskPlan,
    recall: list[dict[str, Any]],
    session_context: str,
) -> BoundedExecutionResult | None:
    """Run a non-LLM-loop plan, or return ``None`` when the LLM loop should run."""

    if plan.intent in DETERMINISTIC_INTENTS:
        reply, observation = await runner._deterministic_dispatch(  # noqa: SLF001
            plan,
            text,
            recall,
            session_context,
        )
        return BoundedExecutionResult(reply=reply, tool_calls=[], tool_observations=[], observation=observation)

    if plan.intent in DIRECT_TURN_INTENTS:
        direct = await run_direct_turn(
            plan=plan,
            user_text=text,
            execute_tool=runner._execute_tool,  # noqa: SLF001
        )
        return BoundedExecutionResult(
            reply=direct.reply,
            observation=direct.observation,
            tool_calls=direct.tool_calls,
            tool_observations=[],
            iterations=direct.iterations,
            run_id=direct.run_id,
        )

    if plan.intent == "desktop_doc_assessment":
        reply, tool_calls, tool_obs = await runner._run_desktop_doc_assessment(text, plan)  # noqa: SLF001
    elif plan.intent == "local_html_artifact":
        reply, tool_calls, tool_obs = await runner._run_local_html_artifact(text, plan)  # noqa: SLF001
    elif plan.intent == "local_markdown_artifact":
        reply, tool_calls, tool_obs = await runner._run_local_markdown_artifact(text, plan)  # noqa: SLF001
    elif plan.intent == "open_recent_artifact":
        reply, tool_calls, tool_obs = await runner._run_open_recent_artifact(plan)  # noqa: SLF001
    elif plan.intent == "install_recent_artifact":
        reply, tool_calls, tool_obs = await runner._run_install_recent_artifact(plan)  # noqa: SLF001
    elif plan.intent == "remove_recent_artifact":
        reply, tool_calls, tool_obs = await runner._run_remove_recent_artifact(plan)  # noqa: SLF001
    elif plan.intent == "project_check":
        reply, tool_calls, tool_obs = await run_project_check(plan, runner._execute_tool)  # noqa: SLF001
    elif plan.intent == "code_engineer_task":
        reply, tool_calls, tool_obs = await runner._run_code_engineer_task(text, plan)  # noqa: SLF001
    elif plan.intent == "split_small_task":
        reply, tool_calls, tool_obs = await runner._run_split_small_task(text, plan)  # noqa: SLF001
    elif plan.intent == "verify_previous_task":
        reply, tool_calls, tool_obs = await runner._run_verify_previous_task(plan)  # noqa: SLF001
    elif plan.intent == "fast_research":
        reply, tool_calls, tool_obs = await run_fast_research(
            str(plan.args.get("query") or text),
            execute_tool=runner._execute_tool,  # noqa: SLF001
            unwrap_tool_payload=runner._unwrap_tool_payload,  # noqa: SLF001
            extract_web_search_items=runner._extract_web_search_items,  # noqa: SLF001
            synthesize_answer=runner._synthesize_answer_from_tool_observations,  # noqa: SLF001
            fallback_reply=runner._fallback_reply_from_tool_observations,  # noqa: SLF001
        )
    else:
        return None

    return BoundedExecutionResult(reply=reply, tool_calls=tool_calls, tool_observations=tool_obs)
