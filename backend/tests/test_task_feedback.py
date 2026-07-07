from __future__ import annotations

from backend.core import task_feedback
from backend.core.execution_kinds import USER_PROGRESS_LABELS_BY_PLAN_INTENT
from backend.core.intent_router import TaskPlan


def test_task_progress_labels_keep_explicit_user_facing_boundary():
    assert set(USER_PROGRESS_LABELS_BY_PLAN_INTENT) == {
        "browser_action",
        "fast_research",
        "local_html_artifact",
        "local_markdown_artifact",
        "open_recent_artifact",
        "install_recent_artifact",
        "remove_recent_artifact",
        "git_status",
        "project_check",
        "code_engineer_task",
        "local_doc_lookup",
        "local_file_read",
        "direct_shell",
    }
    labels = task_feedback.task_progress_labels(TaskPlan(
        "general_task",
        None,
        {"kind": "code_work"},
        "用户请求需要工具执行",
    ))

    assert labels["planned"] == "准备动手"
    assert labels["executing"] == "正在修改代码"
    assert labels["verifying"] == "正在检查结果"
