"""Deterministic intent routing for Commander.

This is the narrow layer that maps user text plus session context to a
``TaskPlan`` before the LLM loop is considered.  It owns no execution; it only
decides whether a request is a bounded local task, control reply, or chat loop.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.core.code_task_planning import (
    extract_code_engineer_task,
    extract_split_small_task_request,
    extract_verify_previous_task_request,
)
from backend.core.desktop_docs import (
    extract_desktop_doc_assessment_request,
    extract_local_file_read_request,
)
from backend.core.local_action_planning import (
    extract_browser_action_request,
    extract_direct_shell_command,
    extract_fast_research_query,
    extract_git_status_request,
    extract_project_check_request,
)
from backend.core.local_artifact_planning import (
    explicit_local_artifact_from_text,
    extract_local_html_artifact_request,
    extract_local_markdown_artifact_request,
    extract_recent_artifact_install_request,
    extract_recent_artifact_open_request,
    extract_recent_artifact_remove_request,
    extract_recent_html_artifact_revision_request,
)
from backend.core.local_artifacts import (
    should_direct_html_artifact,
    should_direct_markdown_artifact,
)
from backend.core.local_doc_shortcuts import (
    LOCAL_DOC_SHORTCUTS,
    LocalDocShortcut,
    check_local_doc,
)
from backend.core.task_interpreter import infer_task_contract

IntentCheck = Callable[[str, str], bool]
IntentPattern = tuple[str, str | None, str, IntentCheck]


@dataclass
class TaskPlan:
    """Lightweight task plan used by the Commander orchestration layer."""

    intent: str
    tool: str | None
    args: dict[str, Any]
    reason: str


def is_gateway_restart_request(compact: str, norm: str) -> bool:
    gateway = "网关" in compact or "gateway" in norm
    restart = any(keyword in compact for keyword in ("重启", "重新启动", "restart", "reload"))
    return gateway and restart


# Static intents are intentionally minimal.  Only true system-control
# commands that must bypass the LLM loop are kept here.  Capability
# classification and task-shape inference are delegated to the model and
# to ``task_contract`` / ``task_interpreter``.  Add new entries only when
# the command is a hard system-control action that the model cannot
# safely execute itself.
SYSTEM_CONTROL_INTENTS: tuple[IntentPattern, ...] = (
    ("gateway_restart", None, "用户要求重启 lengxiaobei 后端网关", is_gateway_restart_request),
)


def normalize_text(text: str) -> tuple[str, str]:
    """Return (lowercased, compact-without-whitespace-lowercased)."""
    norm = text.lower()
    compact = "".join(norm.split())
    return norm, compact


def plan_text(
    text: str,
    *,
    session_context: str = "",
    intent_table: list[IntentPattern] | None = None,
    local_doc_shortcuts: list[LocalDocShortcut] | None = None,
) -> TaskPlan:
    """Route user text to the deterministic pre-LLM task plan."""
    norm, compact = normalize_text(text)
    task_contract = infer_task_contract(text)
    # Only true system-control intents get deterministic handling.
    # Everything else (research, artifact creation, code edits, file ops,
    # etc.) is delegated to the LLM loop, which now reasons over the
    # ``TaskContract`` capabilities rather than a pre-LLM intent table.
    if "capability_boundary" in task_contract.capabilities:
        return TaskPlan("chat", None, {}, "能力边界问题交给模型回答")
    if "reference_agent_boundary" in task_contract.capabilities:
        return TaskPlan("chat", None, {}, "外部 Agent 参考边界交给模型回答")
    if not session_context.strip() and looks_like_unanchored_continue_request(text):
        return TaskPlan("unanchored_continue", None, {}, "缺少可继续的上文，不能自由猜测本地任务")

    split_small_task = extract_split_small_task_request(text, task_contract)
    if split_small_task:
        return TaskPlan(
            "split_small_task",
            None,
            split_small_task,
            "用户请求把失败任务拆成最小可验证动作",
        )

    verify_previous_task = extract_verify_previous_task_request(
        text,
        task_contract,
        explicit_artifact=explicit_local_artifact_from_text(text),
    )
    if verify_previous_task:
        return TaskPlan(
            "verify_previous_task",
            None,
            verify_previous_task,
            "用户请求补一次真实检查",
        )

    for intent, tool, reason, check_fn in intent_table or SYSTEM_CONTROL_INTENTS:
        if check_fn(compact, norm):
            return TaskPlan(intent, tool, {}, reason)

    local_doc = check_local_doc(
        compact,
        norm,
        shortcuts=local_doc_shortcuts or LOCAL_DOC_SHORTCUTS,
    )
    if local_doc is not None:
        label, path = local_doc
        return TaskPlan(
            "local_doc_lookup",
            "filesystem_read",
            {"path": path},
            label,
        )

    direct_shell = extract_direct_shell_command(text)
    if direct_shell:
        return TaskPlan(
            "direct_shell",
            "shell_readonly",
            {"command": direct_shell, "timeout": 30},
            "用户明确要求运行本地命令",
        )

    git_status = extract_git_status_request(text)
    if git_status:
        return TaskPlan(
            "git_status",
            None,
            git_status,
            "用户请求查看代码提交状态",
        )

    project_check = extract_project_check_request(text)
    if project_check:
        return TaskPlan(
            "project_check",
            None,
            project_check,
            "用户请求运行项目检查/测试",
        )

    browser_action = extract_browser_action_request(text)
    if browser_action:
        tool = browser_action.pop("tool")
        return TaskPlan(
            "browser_action",
            tool,
            browser_action,
            "用户明确请求打开浏览器或用浏览器搜索",
        )

    if "analyze_provided_context" in task_contract.capabilities:
        return TaskPlan(
            "chat",
            None,
            {},
            "用户消息已包含可分析内容，直接基于消息回答",
        )

    fast_research = extract_fast_research_query(text)
    if fast_research:
        return TaskPlan(
            "fast_research",
            None,
            {"query": fast_research},
            "用户请求新闻/资讯类快速研究",
        )

    local_file_read = extract_local_file_read_request(text)
    if local_file_read:
        return TaskPlan(
            "local_file_read",
            "filesystem_read",
            local_file_read,
            "用户请求读取明确本地文件",
        )

    desktop_doc_assessment = extract_desktop_doc_assessment_request(text)
    if desktop_doc_assessment:
        return TaskPlan(
            "desktop_doc_assessment",
            None,
            desktop_doc_assessment,
            "用户请求评估桌面本地文档",
        )

    recent_artifact_remove = extract_recent_artifact_remove_request(
        text,
        session_context,
    )
    if recent_artifact_remove:
        return TaskPlan(
            "remove_recent_artifact",
            None,
            recent_artifact_remove,
            "用户请求删除最近生成的本地产物",
        )

    recent_artifact_install = extract_recent_artifact_install_request(
        text,
        session_context,
    )
    if recent_artifact_install:
        return TaskPlan(
            "install_recent_artifact",
            None,
            recent_artifact_install,
            "用户请求把最近生成的本地产物安装到桌面",
        )

    recent_artifact_open = extract_recent_artifact_open_request(
        text,
        session_context,
    )
    if recent_artifact_open:
        return TaskPlan(
            "open_recent_artifact",
            None,
            recent_artifact_open,
            "用户请求打开最近生成的本地产物",
        )

    recent_artifact_revision = extract_recent_html_artifact_revision_request(
        text,
        session_context,
    )
    if recent_artifact_revision:
        return TaskPlan(
            "local_html_artifact",
            None,
            recent_artifact_revision,
            "用户请求修改最近生成的本地 HTML 产物",
        )

    immediate_html_artifact = extract_local_html_artifact_request(text)
    if immediate_html_artifact and should_direct_html_artifact(text):
        return TaskPlan(
            "local_html_artifact",
            None,
            immediate_html_artifact,
            "用户请求直接生成可用的本地 HTML 产物",
        )

    immediate_markdown_artifact = extract_local_markdown_artifact_request(text)
    if immediate_markdown_artifact and should_direct_markdown_artifact(text):
        return TaskPlan(
            "local_markdown_artifact",
            None,
            immediate_markdown_artifact,
            "用户请求直接生成可用的本地 Markdown 文档",
        )

    local_html_artifact = immediate_html_artifact
    if local_html_artifact:
        return TaskPlan(
            "local_html_artifact",
            None,
            local_html_artifact,
            "用户请求生成可打开的本地 HTML 产物",
        )

    code_engineer_task = extract_code_engineer_task(text)
    if code_engineer_task:
        return TaskPlan(
            "code_engineer_task",
            "code_engineer",
            code_engineer_task,
            "用户请求修改项目代码",
        )

    if task_contract.requires_tools:
        if task_contract.capabilities == ["system_status"]:
            return TaskPlan(
                "system_status",
                "system_status",
                {},
                "用户请求查看本地系统/模型状态",
            )
        return TaskPlan(
            "general_task",
            None,
            {
                "objective": task_contract.objective,
                "kind": task_contract.kind,
                "capabilities": task_contract.capabilities,
            },
            "用户请求需要工具执行",
        )

    return TaskPlan("chat", None, {}, "普通对话，由模型自主决定工具使用")


def looks_like_unanchored_continue_request(text: str) -> bool:
    compact = re.sub(r"\s+", "", text or "")
    if not compact:
        return False
    return compact in {
        "继续",
        "继续吧",
        "继续做",
        "继续做吧",
        "继续改",
        "继续改吧",
        "继续改造",
        "继续改造吧",
        "接着",
        "接着做",
        "接着做吧",
        "接着改",
        "接着改吧",
    }
