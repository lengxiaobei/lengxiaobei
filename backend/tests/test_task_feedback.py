from __future__ import annotations

from types import SimpleNamespace

from backend.core import task_feedback
from backend.core.execution_kinds import USER_PROGRESS_LABELS_BY_PLAN_INTENT
from backend.core.intent_router import TaskPlan
from backend.core.task_contract import TaskContract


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


def test_memory_search_miss_reports_checked_query_without_punting_to_user():
    plan = TaskPlan(
        "general_task",
        None,
        {"kind": "local_work", "objective": "查一下聊天记录里的八项原则"},
        "用户请求需要工具执行",
    )
    contract = TaskContract(
        objective="查一下聊天记录里的八项原则",
        kind="local_work",
        capabilities=["memory_search"],
        requires_tools=True,
        preferred_tools=["memory_search"],
    )
    assessment = SimpleNamespace(
        status="completed_unverified",
        evidence=SimpleNamespace(
            tools_used=["memory_search"],
            memory_queries=["八项原则"],
            memory_results=[],
            files_read=[],
            files_changed=[],
            commands_run=[],
            web_queries=[],
            browser_actions=[],
            artifacts=[],
            verification=[],
            failures=[],
        ),
    )

    reply = task_feedback.compact_general_task_reply(
        plan,
        contract,
        assessment,
        "你把关键词或时间点贴一下，我再帮你找。",
    )

    assert "我查了记忆和其他会话索引" in reply
    assert "八项原则" in reply
    assert "贴" not in reply
    assert "关键词" not in reply
