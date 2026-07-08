"""User-visible task progress and evidence summarization helpers."""

from __future__ import annotations

import re
from typing import Any

from backend.core.execution_kinds import USER_PROGRESS_LABELS_BY_PLAN_INTENT
from backend.core.stream_events import emit_stream_event
from backend.core.task_contract import TaskContract


GENERAL_TASK_INTENT = "general_task"
SPLIT_SMALL_TASK_INTENT = "split_small_task"
VERIFY_PREVIOUS_TASK_INTENT = "verify_previous_task"

RECOVERY_TASK_INTENTS = frozenset({
    GENERAL_TASK_INTENT,
    SPLIT_SMALL_TASK_INTENT,
    VERIFY_PREVIOUS_TASK_INTENT,
})

RECOVERY_PROGRESS_BY_KIND = {
    "research": "正在查资料",
    "browser_work": "正在操作浏览器",
    "code_work": "正在修改代码",
    "local_work": "正在处理本地事项",
    "analysis": "正在分析",
}


def assessment_contract_for_plan(plan: Any, contract: TaskContract) -> TaskContract:
    """Adjust the assessment contract for special deterministic plans."""
    if plan.intent != VERIFY_PREVIOUS_TASK_INTENT:
        return contract
    args = plan.args if isinstance(plan.args, dict) else {}
    objective = (
        str(args.get("original_objective") or "").strip()
        or str(args.get("objective") or "").strip()
        or contract.objective
    )
    return TaskContract(
        objective=objective[:240] or "补检查",
        kind="local_work",
        capabilities=["verification"],
        requires_tools=True,
        artifact_expected=False,
        verification_required=True,
        browser_expected=False,
        acceptance_checks=["必须实际运行检查命令或文件存在性检查"],
        preferred_tools=["shell_exec", "shell_readonly"],
        reason="verify a previous task with direct evidence",
    )


def emit_task_progress(plan: Any, stage: str, *, status: str = "") -> None:
    """Surface coarse progress for bounded/direct turns."""
    labels = task_progress_labels(plan)
    label = labels.get(stage) or labels.get("executing") or "正在处理"
    if stage == "done":
        label = {
            "completed": "已完成",
            "answered": "已回答",
            "completed_unverified": "已执行，待检查",
            "incomplete": "事情没做完整",
            "blocked": "卡住了",
            "stalled": "还没真正执行",
        }.get(status, "已结束")
    emit_stream_event("turn.progress", {
        "stage": stage,
        "status": status,
        "label": label,
        "detail": task_progress_detail(plan),
    })


def task_progress_labels(plan: Any) -> dict[str, str]:
    """Return user-facing progress labels for a plan."""
    if plan.intent in RECOVERY_TASK_INTENTS:
        kind = str((plan.args or {}).get("kind") or "")
        executing = RECOVERY_PROGRESS_BY_KIND.get(kind, "正在执行")
        if plan.intent == SPLIT_SMALL_TASK_INTENT:
            executing = "正在拆小执行"
        if plan.intent == VERIFY_PREVIOUS_TASK_INTENT:
            executing = "正在补检查"
        return {
            "planned": "准备动手",
            "executing": executing,
            "verifying": "正在检查结果",
        }
    labels = USER_PROGRESS_LABELS_BY_PLAN_INTENT.get(plan.intent, {"executing": "正在执行"})
    return {
        "planned": "准备动手",
        "verifying": "正在检查结果",
        **labels,
    }


def task_progress_detail(plan: Any) -> str:
    """Return a compact user-facing detail line for progress events."""
    args = plan.args if isinstance(plan.args, dict) else {}
    for key in (
        "title", "query", "url", "path", "target_path", "task",
        "original_objective", "objective", "mode",
    ):
        value = str(args.get(key) or "").strip()
        if value:
            return value[:120]
    return (plan.reason or "处理中")[:120]


def compact_general_task_reply(
    plan: Any,
    contract: TaskContract,
    assessment: Any,
    reply: str,
) -> str:
    """Collapse broad tool-backed task replies into a short user result."""
    if plan.intent not in RECOVERY_TASK_INTENTS:
        return reply
    status = str(getattr(assessment, "status", "") or "")
    if status == "answered":
        return reply

    evidence = getattr(assessment, "evidence", None)
    evidence_lines = general_task_evidence_lines(evidence)
    user_reply = (reply or "").strip()
    objective = (
        str((plan.args or {}).get("original_objective") or "").strip()
        or str((plan.args or {}).get("objective") or "").strip()
        or str((plan.args or {}).get("task") or "").strip()
        or str(getattr(contract, "objective", "") or "").strip()
        or "这轮任务"
    )
    brief_answer_requested = _brief_answer_requested(objective)
    record_requested = _processing_record_requested(objective)
    memory_miss_reply = _memory_search_miss_reply_if_needed(
        plan,
        contract,
        evidence,
        user_reply,
        objective,
    )
    if memory_miss_reply:
        return memory_miss_reply

    if plan.intent == GENERAL_TASK_INTENT and _is_user_facing_general_task_reply(user_reply):
        if brief_answer_requested:
            return user_reply
        lines = [user_reply]
        if record_requested and evidence_lines and "执行细节：" not in user_reply:
            lines.append("")
            lines.append("执行细节：")
            lines.extend(evidence_lines)
        next_action = _general_task_next_action(status)
        if next_action and next_action not in user_reply:
            lines.append("")
            lines.append(next_action)
        return "\n".join(lines).strip()

    source_file_answer = _source_file_answer_from_evidence(objective, evidence)
    if plan.intent == GENERAL_TASK_INTENT and source_file_answer:
        if brief_answer_requested:
            return source_file_answer
        lines = [source_file_answer]
        if record_requested and evidence_lines:
            lines.append("")
            lines.append("执行细节：")
            lines.extend(evidence_lines)
        return "\n".join(lines).strip()

    if plan.intent == SPLIT_SMALL_TASK_INTENT:
        title = {
            "completed": "已拆小执行",
            "completed_unverified": "已拆小执行，待检查",
            "incomplete": "拆小后仍没做完整",
            "blocked": "拆小后仍卡住",
            "stalled": "拆小后仍没执行",
        }.get(status, "已拆小处理")
    elif plan.intent == VERIFY_PREVIOUS_TASK_INTENT:
        title = {
            "completed": "检查通过",
            "completed_unverified": "检查已执行，仍需确认",
            "incomplete": "检查没做完整",
            "blocked": "检查没跑通",
            "stalled": "检查没有真正执行",
        }.get(status, "检查已处理")
    else:
        title = {
            "completed": "只拿到了执行摘要，还没有形成可用结论",
            "completed_unverified": "已执行，待检查",
            "incomplete": "这轮没做完整",
            "blocked": "这轮卡住了",
            "stalled": "这次没有真正执行",
        }.get(status, "这轮已处理")

    lines = [f"{title}：{objective}"]
    if evidence_lines:
        if record_requested or plan.intent != GENERAL_TASK_INTENT:
            lines.append("")
            lines.append("执行细节：" if record_requested else "做过的事：")
            lines.extend(evidence_lines)
        else:
            summary_lines = general_task_evidence_summary_lines(evidence)
            if summary_lines:
                lines.append("")
                lines.append("实际动作：")
                lines.extend(summary_lines)

    next_action = _general_task_next_action(status)
    if next_action:
        lines.append("")
        lines.append(next_action)
    return "\n".join(lines).strip() or reply


def _brief_answer_requested(objective: str) -> bool:
    text = objective or ""
    lowered = text.lower()
    compact = "".join(lowered.split())
    return any(marker in compact for marker in (
        "只给", "只要", "只输出", "一句理由", "一句话", "别展开", "不要展开",
        "不用解释", "不要解释",
    )) or any(marker in lowered for marker in (
        "just give", "only give", "one sentence", "no explanation",
    ))


def _processing_record_requested(objective: str) -> bool:
    text = objective or ""
    lowered = text.lower()
    compact = "".join(lowered.split())
    return any(marker in compact for marker in (
        "处理记录", "执行记录", "操作记录", "调用记录", "工具记录",
        "展开记录", "列出记录", "带上记录", "保留记录",
        "证据链", "执行细节", "调用细节", "详细过程",
    )) or any(marker in lowered for marker in (
        "show evidence", "include evidence", "show tool log", "include tool log",
        "execution details", "detailed steps",
    ))


def _general_task_next_action(status: str) -> str:
    return {
        "completed_unverified": "下一步：补一次检查，确认结果真的可用。",
        "incomplete": "下一步：把目标拆小，只补缺的那一步。",
        "blocked": "下一步：换一种执行方式，或先解决上面的阻塞点。",
        "stalled": "下一步：重新拆成一个能直接执行的最小动作。",
    }.get(status, "")


def _is_user_facing_general_task_reply(reply: str) -> bool:
    """Keep real conclusions, replace only internal process dumps."""
    text = (reply or "").strip()
    if not text:
        return False
    lowered = text.lower()
    internal_markers = (
        "## 执行日志",
        "命令输出：",
        "进入诊断阶段",
        "当前阶段",
        "本轮任务契约",
        "任务契约",
        "内部过程",
        "准备继续分析",
        "tool-backed work",
        "task_contract",
        "<tool",
        "把输出贴回来",
        "要我跑吗",
        "要我执行吗",
        "要我验证吗",
    )
    if any(marker.lower() in lowered for marker in internal_markers):
        return False
    compact = "".join(text.split())
    if re.search(r"要我.{0,10}(跑|查|读|改|找|拆|列|整理|继续|动|执行|验证).{0,4}(吗|？|\?)", compact):
        return False
    return True


def _memory_search_miss_reply_if_needed(
    plan: Any,
    contract: TaskContract,
    evidence: Any,
    reply: str,
    objective: str,
) -> str:
    if plan.intent != GENERAL_TASK_INTENT or evidence is None:
        return ""
    tools_used = set(getattr(evidence, "tools_used", []) or [])
    capabilities = set(getattr(contract, "capabilities", []) or [])
    if "memory_search" not in tools_used and "memory_search" not in capabilities:
        return ""
    if not _memory_search_reply_punts_to_user(reply):
        return ""

    queries = [str(item).strip() for item in (getattr(evidence, "memory_queries", []) or []) if str(item or "").strip()]
    memory_results = [str(item).strip() for item in (getattr(evidence, "memory_results", []) or []) if str(item or "").strip()]
    if memory_results and not _memory_results_are_only_self_hits(memory_results, objective):
        return ""
    query = short_list(queries, limit=1, width=80)
    target = f"「{query[0]}」" if query else "这件事"
    return (
        f"我查了记忆和其他会话索引，没找到{target}的可用正文。\n"
        "结论：当前记忆索引里没有能确认的内容；这轮不能把它当成已找到来回答。"
    )


def _memory_search_reply_punts_to_user(reply: str) -> bool:
    text = "".join((reply or "").split()).lower()
    if not text:
        return False
    punt_markers = (
        "给我一个最小信息",
        "把关键词",
        "给关键词",
        "原会话关键词",
        "关键词",
        "时间点",
        "原文",
        "贴出来",
        "贴过来",
        "贴一段",
        "直接把",
        "你告诉我",
        "你能把",
        "你可以把",
        "提供一下",
        "provide",
        "keyword",
        "paste",
    )
    return any(marker in text for marker in punt_markers)


def _memory_results_are_only_self_hits(results: list[str], objective: str) -> bool:
    objective_compact = "".join((objective or "").split())
    if not objective_compact:
        return False
    for result in results:
        result_compact = "".join((result or "").split())
        if not result_compact:
            continue
        if result_compact == objective_compact:
            continue
        if result_compact in objective_compact or objective_compact in result_compact:
            continue
        return False
    return True


def _source_file_answer_from_evidence(objective: str, evidence: Any) -> str:
    text = (objective or "").lower()
    compact = "".join(text.split())
    asks_for_source_file = (
        any(marker in compact for marker in ("源头", "源码入口", "文件名", "哪个文件", "导致"))
        or any(marker in text for marker in ("source file", "entry file", "which file"))
    )
    if not asks_for_source_file or evidence is None:
        return ""

    candidates: list[tuple[str, str]] = []
    for attr, label in (
        ("files_changed", "本轮改动过"),
        ("files_read", "本轮读取过"),
        ("artifacts", "本轮产出过"),
    ):
        for item in getattr(evidence, attr, []) or []:
            path = str(item or "").strip()
            if _looks_like_source_or_skill_file(path):
                candidates.append((path, label))
    if not candidates:
        return ""

    target, action = candidates[0]
    reason = _source_file_reason(target, action, objective)
    return f"最可能的源头文件是 `{target}`。\n理由：{reason}"


def _source_file_reason(path: str, action: str, objective: str = "") -> str:
    lowered = (path or "").lower()
    objective_text = (objective or "").lower()
    if lowered.endswith("backend/core/prompting.py"):
        return (
            "它负责构造普通聊天、工具循环和任务收尾的提示词；回复僵硬、流程味太重、"
            "把聊天说成任务汇报，通常会先从这里传导出来。"
        )
    if lowered.endswith("backend/core/response_formatting.py"):
        return (
            "它是最终回复进入前台前的清洗出口；如果内部脚手架、推回用户的话术或工具痕迹漏出来，"
            "这里会直接影响用户看到的结果。"
        )
    if lowered.endswith("backend/core/task_contract.py"):
        return (
            "它决定用户这句话被当成聊天、分析还是本地任务；一旦分类错了，后面就会走错回复策略。"
        )
    if lowered.endswith("backend/core/commander.py"):
        return (
            "它是对话总入口，负责任务路由、工具循环和最终回复整理；核心循环里的状态判断会直接影响前台体验。"
        )
    if "回复" in objective_text or "僵硬" in objective_text or "chat" in objective_text:
        return f"{action}这个文件；它位于回复链路里，最可能影响这类前台话术和任务收尾体验。"
    return f"{action}这个文件；它是源码、配置或技能说明文件，和这轮定位请求直接相关。"


def _looks_like_source_or_skill_file(path: str) -> bool:
    lowered = path.lower()
    return bool(path) and (
        lowered.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".md", ".json", ".yaml", ".yml"))
        or lowered.endswith("skill.md")
    )


def general_task_evidence_lines(evidence: Any) -> list[str]:
    """Format actual evidence into short user-readable bullets."""
    if evidence is None:
        return []
    rows: list[str] = []
    changed = short_list(getattr(evidence, "files_changed", []) or [])
    artifacts = short_list(getattr(evidence, "artifacts", []) or [])
    read = short_list(getattr(evidence, "files_read", []) or [])
    commands = short_list(getattr(evidence, "commands_run", []) or [])
    browser = short_list(getattr(evidence, "browser_actions", []) or [])
    web = short_list(getattr(evidence, "web_queries", []) or [])
    checks = short_list(getattr(evidence, "verification", []) or [])
    failures = short_list(getattr(evidence, "failures", []) or [])

    if changed or artifacts:
        rows.append(f"- 处理文件：{'；'.join(changed or artifacts)}")
    if read:
        rows.append(f"- 读过：{'；'.join(read)}")
    if commands:
        rows.append(f"- 运行：{'；'.join(commands)}")
    if browser:
        rows.append(f"- 浏览器：{'；'.join(browser)}")
    elif web:
        rows.append(f"- 查询：{'；'.join(web)}")
    if checks:
        rows.append(f"- 检查：{'；'.join(checks)}")
    if failures:
        rows.append(f"- 问题：{'；'.join(failures)}")
    return rows


def general_task_evidence_summary_lines(evidence: Any) -> list[str]:
    """Format evidence as counts instead of raw command/tool logs."""
    if evidence is None:
        return []
    rows: list[str] = []
    changed_count = _count_unique([
        *(getattr(evidence, "files_changed", []) or []),
        *(getattr(evidence, "artifacts", []) or []),
    ])
    read_count = _count_unique(getattr(evidence, "files_read", []) or [])
    command_count = _count_unique(getattr(evidence, "commands_run", []) or [])
    browser_count = _count_unique(getattr(evidence, "browser_actions", []) or [])
    web_count = _count_unique(getattr(evidence, "web_queries", []) or [])
    check_count = _count_unique(getattr(evidence, "verification", []) or [])
    failure_count = _count_unique(getattr(evidence, "failures", []) or [])

    if changed_count:
        rows.append(f"- 处理了 {changed_count} 个文件")
    if read_count:
        rows.append(f"- 读取了 {read_count} 个文件")
    if command_count:
        rows.append(f"- 运行了 {command_count} 项本地命令")
    if browser_count:
        rows.append(f"- 完成了 {browser_count} 次浏览器操作")
    elif web_count:
        rows.append(f"- 完成了 {web_count} 次查询")
    if check_count:
        rows.append(f"- 完成了 {check_count} 项检查")
    if failure_count:
        rows.append(f"- 发现了 {failure_count} 个问题")
    return rows


def short_list(values: list[Any], *, limit: int = 3, width: int = 96) -> list[str]:
    """Return a short de-duplicated list with width caps."""
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        if len(text) > width:
            text = text[: width - 1] + "…"
        if text not in result:
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _count_unique(values: list[Any]) -> int:
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if text:
            seen.add(text)
    return len(seen)
