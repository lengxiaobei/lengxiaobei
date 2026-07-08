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

BROWSER_WORK_PLAN_INTENTS = frozenset(
    {
        "browser_action",
    }
)

RESEARCH_PLAN_INTENTS = frozenset(
    {
        "fast_research",
    }
)

BOUNDED_PLAN_EXECUTOR_KINDS: dict[str, str] = {
    "desktop_doc_assessment": "local_work",
    "git_status": "local_work",
    "project_check": "local_work",
    **{intent: "local_artifact" for intent in LOCAL_ARTIFACT_PLAN_INTENTS},
    **{intent: "code_work" for intent in CODE_WORK_PLAN_INTENTS},
    "fast_research": "research",
}

USER_PROGRESS_LABELS_BY_PLAN_INTENT: dict[str, dict[str, str]] = {
    "browser_action": {"executing": "正在操作浏览器"},
    "fast_research": {"executing": "正在查资料"},
    "git_status": {"executing": "正在查看代码状态"},
    "local_html_artifact": {"executing": "正在生成本地页面"},
    "local_markdown_artifact": {"executing": "正在写文档"},
    "open_recent_artifact": {"executing": "正在打开产物"},
    "install_recent_artifact": {"executing": "正在安装桌面入口"},
    "remove_recent_artifact": {"executing": "正在清理产物"},
    "project_check": {"executing": "正在跑检查"},
    "code_engineer_task": {"executing": "正在修改代码"},
    "local_doc_lookup": {"executing": "正在读取本地文档"},
    "local_file_read": {"executing": "正在读取文件"},
    "direct_shell": {"executing": "正在运行命令"},
    "system_status": {"executing": "正在查看本地状态"},
}


def execution_kind_for_plan_intent(plan_intent: str, contract_kind: str) -> str:
    """Return the user-facing task kind for a legacy plan intent."""

    if plan_intent in BROWSER_WORK_PLAN_INTENTS:
        return "browser_work"
    if plan_intent in RESEARCH_PLAN_INTENTS:
        return "research"
    if plan_intent in BOUNDED_PLAN_EXECUTOR_KINDS:
        return BOUNDED_PLAN_EXECUTOR_KINDS[plan_intent]
    return contract_kind or "local_work"
