"""Shared execution-kind mapping for plan intents.

Keep this module pure: it is allowed to describe existing execution buckets,
but it should not route requests or introduce new product abilities.
"""

from __future__ import annotations


LOCAL_ARTIFACT_PLAN_INTENTS = frozenset(
    {
        "local_html_artifact",
        "local_markdown_artifact",
        "open_recent_artifact",
        "install_recent_artifact",
        "remove_recent_artifact",
    }
)

CODE_WORK_PLAN_INTENTS = frozenset(
    {
        "code_engineer_task",
        "split_small_task",
        "verify_previous_task",
    }
)

RESEARCH_PLAN_INTENTS = frozenset(
    {
        "fast_research",
        "browser_action",
    }
)

BOUNDED_PLAN_EXECUTOR_KINDS: dict[str, str] = {
    "desktop_doc_assessment": "local_work",
    "project_check": "local_work",
    **{intent: "local_artifact" for intent in LOCAL_ARTIFACT_PLAN_INTENTS},
    **{intent: "code_work" for intent in CODE_WORK_PLAN_INTENTS},
    "fast_research": "research",
}


def execution_kind_for_plan_intent(plan_intent: str, contract_kind: str) -> str:
    """Return the user-facing task kind for a legacy plan intent."""

    if plan_intent in LOCAL_ARTIFACT_PLAN_INTENTS:
        return "local_artifact"
    if plan_intent in CODE_WORK_PLAN_INTENTS:
        return "code_work"
    if plan_intent in RESEARCH_PLAN_INTENTS:
        return "research"
    return contract_kind or "local_work"
