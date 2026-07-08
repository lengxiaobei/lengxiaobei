"""Planning extractors for code work and failure recovery."""

from __future__ import annotations

import re
from typing import Any

from backend.core.task_contract import TaskContract
from backend.core.task_interpreter import infer_task_contract
from backend.core.text_parsing import extract_labeled_line, split_labeled_values


def extract_foreground_chat_improvement_task(
    text: str,
    session_context: str = "",
) -> dict[str, Any] | None:
    """Detect requests to improve the current foreground chat loop."""
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    if _is_plan_or_advice_only_request(raw, compact, lowered):
        return None
    context_lowered = (session_context or "").lower()
    context_compact = re.sub(r"\s+", "", context_lowered)

    mutation_hit = any(marker in compact or marker in lowered for marker in (
        "优化", "改进", "改造", "更改", "修复", "修一下", "改一下", "继续改",
        "继续优化", "继续改造", "接着改", "调整", "收紧", "砍掉",
        "fix", "patch", "improve", "optimize", "refactor", "update",
    ))
    if not mutation_hit:
        return None

    if extract_code_target_files(raw):
        return None

    chat_surface_hit = any(marker in compact or marker in lowered for marker in (
        "聊天", "对话", "回复", "webui", "web ui", "任务入口", "任务卡",
        "执行卡", "证据", "闭环", "用户看懂", "看不懂", "chat", "message",
        "composer", "工作搭子", "工作达子",
    ))
    generic_ui_hit = any(marker in compact or marker in lowered for marker in (
        "前台", "界面", "页面",
    ))
    project_specific = any(marker in compact or marker in lowered for marker in (
        "项目里", "项目里的", "项目中", "源码", "代码库", "仓库",
        "frontend/src", "backend/", "src/",
    ))
    if project_specific and not chat_surface_hit:
        return None

    context_surface_hit = any(marker in context_compact or marker in context_lowered for marker in (
        "聊天", "对话", "回复", "前台", "前端", "界面", "页面", "webui",
        "web ui", "任务入口", "任务卡", "执行卡", "闭环", "用户看懂",
        "chat", "message", "composer",
    ))
    direct_surface_hit = chat_surface_hit or generic_ui_hit
    if not direct_surface_hit and any(marker in compact for marker in (
        "没看到效果", "没有看到效果", "看不到效果", "没跑通闭环", "没有跑通闭环",
    )):
        direct_surface_hit = context_surface_hit
    pronoun_followup = any(marker in compact for marker in (
        "优化他", "优化它", "优化这个", "改进他", "改进它", "改进这个",
        "改造他", "改造它", "改造这个", "继续改", "继续优化", "继续改造",
    ))
    explicit_pronoun_target = any(marker in compact for marker in (
        "优化他", "优化它", "优化这个", "改进他", "改进它", "改进这个",
        "改造他", "改造它", "改造这个",
    ))
    if not (direct_surface_hit or explicit_pronoun_target or (pronoun_followup and context_surface_hit)):
        return None

    targets = foreground_chat_target_files(raw, compact, context_compact)
    task = (
        "改进冷小北前台聊天/任务执行体验。"
        "目标：冷小北要像能解决问题的工作搭子；普通聊天不要任务审计化，"
        "用户表达不满时先接住问题，真正任务默认只展示进度、结果和必要下一步；"
        "执行细节只能按需折叠到细节里，不要塞进正文；回复避免开发日志式长文和自我解释。"
        "普通回复优先从 backend/core/chat_turn.py 的直接对话入口修，避免再往 sanitizer 或兜底话术里加补丁。"
        f"\n用户原话：{raw[:900]}"
    )
    return {
        "task": task,
        "target_files": targets,
        "max_iterations": 1,
    }


def foreground_chat_target_files(
    raw: str,
    compact: str,
    context_compact: str = "",
) -> list[str]:
    """Return a bounded target set for foreground chat/task UX repairs."""
    text = f"{raw.lower()}\n{compact}\n{context_compact}"
    targets: list[str] = []

    if any(marker in text for marker in (
        "回复", "话术", "文案", "弱智", "不装", "假装", "搭子",
        "reply", "tone", "wording",
    )):
        targets.extend([
            "backend/core/chat_turn.py",
            "backend/tests/test_chat_turn.py",
            "backend/core/task_interpreter.py",
        ])

    if any(marker in text for marker in (
        "任务", "闭环", "证据", "结果", "处理记录", "进度",
        "task", "result", "evidence", "progress",
    )):
        targets.extend([
            "backend/core/task_run.py",
            "backend/core/task_feedback.py",
            "frontend/src/components/Chat/TaskResultCards.tsx",
            "frontend/src/components/Chat/TaskOutcomePanel.tsx",
        ])

    if any(marker in text for marker in (
        "前台", "界面", "页面", "看不懂", "看懂", "webui", "web ui",
        "ui", "message", "chat",
    )):
        targets.extend([
            "frontend/src/components/Chat/MessageList.tsx",
            "frontend/src/components/Chat/TaskBrief.tsx",
            "frontend/src/stores/chatStore.ts",
            "frontend/src/styles.css",
        ])

    if any(marker in text for marker in ("composer", "输入", "发送", "引用", "选中")):
        targets.extend([
            "frontend/src/components/Chat/InputArea.tsx",
            "frontend/src/stores/chatStore.ts",
            "frontend/src/styles.css",
        ])

    if not targets:
        targets.extend([
            "frontend/src/pages/ChatPage.tsx",
            "frontend/src/components/Chat/MessageList.tsx",
            "frontend/src/stores/chatStore.ts",
            "backend/core/commander.py",
        ])

    return _dedupe(targets)[:6]


def extract_code_engineer_task(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    if _is_plan_or_advice_only_request(raw, compact, lowered):
        return None
    mutation_hit = any(marker in compact or marker in lowered for marker in (
        "修改", "修复", "修一下", "改一下", "改成", "改为", "改造", "重构", "实现",
        "添加", "增加", "删除", "删掉", "接入", "配置", "优化",
        "补上", "补一个", "清理", "清理代码", "删代码", "改代码",
        "fix", "patch", "edit", "refactor", "implement", "update",
        "add", "remove", "delete", "wire", "integrate",
    ))
    target_files = extract_code_target_files(raw)
    if any(marker in compact or marker in lowered for marker in (
        "静态意图", "意图路由", "static intent", "deterministic intent",
    )):
        for path in (
            "backend/core/intent_router.py",
            "backend/core/task_interpreter.py",
            "backend/core/deterministic_replies.py",
            "backend/core/commander.py",
        ):
            if path not in target_files:
                target_files.append(path)
    code_target_hit = bool(target_files) or any(marker in compact or marker in lowered for marker in (
        "代码", "源码", "代码库", "项目", "前端", "后端", "接口",
        "组件", "页面", "路由", "测试", "单测", "构建", "仓库", "静态意图",
        "backend", "frontend", "api", "component", "route", "test",
        "repo", "repository", "codebase", "static intent", "deterministic intent",
    ))
    if not (mutation_hit and code_target_hit):
        return None
    return {
        "task": raw[:1200],
        "target_files": target_files[:6],
        "max_iterations": 2,
    }


def extract_code_target_files(text: str) -> list[str]:
    candidates: list[str] = []
    pattern = re.compile(
        r"(?<![\w:/.-])"
        r"(?P<path>(?:[~/]|\./|[A-Za-z0-9_-])[\w./~@+ -]*?"
        r"\.(?:tsx|ts|jsx|js|py|css|html|md|json|yaml|yml|toml|sh))"
    )
    for match in pattern.finditer(text or ""):
        value = match.group("path").strip().strip("`'\"“”‘’，。；;:：)")
        if not value or value.lower().startswith(("http://", "https://")):
            continue
        candidates.append(value)
    unique: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique


def _is_plan_or_advice_only_request(raw: str, compact: str, lowered: str) -> bool:
    explicit_no_code = any(marker in compact or marker in lowered for marker in (
        "先别写代码", "先不要写代码", "暂时别写代码", "暂时不要写代码",
        "先不写代码", "不要直接写代码", "别直接写代码",
        "先定方案", "先定设计", "先设计方案", "确认方案后",
        "do not write code yet", "don't write code yet",
    ))
    planning_surface = any(marker in compact or marker in lowered for marker in (
        "方案", "建议", "执行建议", "设计方案", "整体设计", "完整设计",
        "架构方案", "边界审计", "保留/删除/重构清单", "下一步怎么",
        "下一步到底", "整体分析", "系统架构师", "怎么优化",
        "如何优化", "有必要吗", "继续的必要", "plan", "proposal",
        "advice", "design", "architecture plan", "how should",
        "what should", "any suggestions",
    ))
    asks_for_implementation = any(marker in compact or marker in lowered for marker in (
        "直接改", "开始改", "现在改", "执行清理", "执行改造", "动手改",
        "提交", "生成到桌面", "保存到桌面", "写入文件", "保存成",
        "implement now", "apply the change", "make the change",
    ))
    wants_file_artifact = (
        not explicit_no_code
        and any(marker in compact or marker in lowered for marker in (
            "桌面", "保存", "生成", "写入", "导出",
        ))
    )
    if asks_for_implementation or wants_file_artifact:
        return False
    return explicit_no_code or planning_surface


def _dedupe(items: list[str]) -> list[str]:
    unique: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique


def extract_split_small_task_request(
    text: str,
    task_contract: TaskContract | None = None,
) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    compact = re.sub(r"\s+", "", raw)
    if not (
        "最小可验证动作" in compact
        and ("只执行第一步" in compact or "只选一个最小动作执行" in compact)
    ):
        return None

    original = extract_labeled_line(raw, "原目标") or raw.splitlines()[0].strip()
    previous_status = extract_labeled_line(raw, "上一轮状态")
    failures = split_labeled_values(extract_labeled_line(raw, "失败点"))
    related = split_labeled_values(extract_labeled_line(raw, "已有改动/相关文件"))
    verification = split_labeled_values(extract_labeled_line(raw, "已有检查"))
    target_files = extract_code_target_files("\n".join([original, *related]))
    contract = task_contract or infer_task_contract(raw)
    return {
        "objective": f"拆小执行：{original[:180]}",
        "original_objective": original[:500],
        "previous_status": previous_status[:120],
        "failures": failures[:4],
        "related_files": related[:6],
        "target_files": target_files[:6],
        "previous_verification": verification[:4],
        "kind": contract.kind,
        "capabilities": contract.capabilities,
    }


def extract_verify_previous_task_request(
    text: str,
    task_contract: TaskContract | None = None,
    *,
    explicit_artifact: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    compact = re.sub(r"\s+", "", raw)
    wants_verification = any(marker in compact for marker in (
        "补一次检查",
        "补检查",
        "验证上一轮",
        "确认上一轮任务真的可用",
        "确认结果真的可用",
    ))
    has_previous_task_shape = any(marker in raw for marker in (
        "原目标",
        "相关文件/产物",
        "产物路径",
        "已有命令",
    ))
    if not (wants_verification and has_previous_task_shape):
        return None

    artifact = explicit_artifact
    original = (
        extract_labeled_line(raw, "原目标")
        or (f"检查 {artifact.get('title')}" if artifact else "")
        or raw.splitlines()[0].strip()
    )
    previous_status = extract_labeled_line(raw, "上一轮状态")
    related = split_labeled_values(extract_labeled_line(raw, "相关文件/产物"))
    if artifact:
        artifact_path = str(artifact.get("path") or "").strip()
        launcher_path = str(artifact.get("launcher_path") or "").strip()
        for item in (artifact_path, launcher_path):
            if item and item not in related:
                related.append(item)
    commands = split_labeled_values(extract_labeled_line(raw, "已有命令"))
    failures = split_labeled_values(extract_labeled_line(raw, "已知问题"))
    target_files = extract_code_target_files("\n".join([original, *related]))
    contract = task_contract or infer_task_contract(raw)
    return {
        "objective": f"补检查：{original[:180]}",
        "original_objective": original[:500],
        "previous_status": previous_status[:120],
        "related_files": related[:6],
        "previous_commands": commands[:4],
        "failures": failures[:4],
        "target_files": target_files[:6],
        "kind": "local_work" if artifact else contract.kind,
        "capabilities": contract.capabilities,
        "artifact_check": bool(artifact),
    }
