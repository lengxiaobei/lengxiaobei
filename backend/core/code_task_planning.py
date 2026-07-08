"""Planning extractors for code work and failure recovery."""

from __future__ import annotations

import re
from typing import Any

from backend.core.task_contract import TaskContract
from backend.core.task_interpreter import infer_task_contract
from backend.core.text_parsing import extract_labeled_line, split_labeled_values


def extract_code_engineer_task(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    if _looks_like_thread_coordination_notice(raw):
        return None
    if _is_plan_or_advice_only_request(raw, compact, lowered):
        return None
    mutation_hit = any(marker in compact or marker in lowered for marker in (
        "修改", "修复", "修一下", "改一下", "改成", "改为", "改造", "重构", "实现",
        "更改", "添加", "增加", "删除", "删掉", "接入", "配置", "优化",
        "补上", "补一个", "清理", "清理代码", "删代码", "改代码",
        "fix", "patch", "edit", "refactor", "implement", "update",
        "add", "remove", "delete", "wire", "integrate",
    ))
    target_files = extract_code_target_files(raw)
    if _is_static_intent_cleanup_request(compact, lowered):
        return {
            "task": (
                "收敛静态意图清理路径，只做一个最小可验证改动："
                "让“静态意图清理/收敛/删除”这类请求进入 code_work 合同，"
                "但不要扩大 intent_router 的 SYSTEM_CONTROL_INTENTS 或新增 deterministic reply；"
                "优先在 task_interpreter/code_task_planning 的能力族判断里处理，并补 test_task_planner 回归。"
                f"\n用户原话：{raw[:500]}"
            ),
            "target_files": [
                "backend/core/task_interpreter.py",
                "backend/core/code_task_planning.py",
                "backend/tests/test_task_planner.py",
            ],
            "max_iterations": 1,
        }
    if _is_work_partner_reply_calibration_request(compact, lowered):
        return {
            "task": (
                "校准冷小北普通回复出口，只做一个最小可验证改动："
                "让用户要求“工作搭子/回复不要弱智/答非所问”时，优先从 chat_turn 和 task_interpreter 源头修，"
                "不要新增 response_formatting sanitizer、短语黑名单、backup reply 或二次 LLM polish。"
                f"\n用户原话：{raw[:500]}"
            ),
            "target_files": [
                "backend/core/chat_turn.py",
                "backend/tests/test_chat_turn.py",
                "backend/core/task_interpreter.py",
                "backend/tests/test_task_planner.py",
            ],
            "max_iterations": 1,
        }
    product_surface_hit = any(marker in compact or marker in lowered for marker in (
        "冷小北", "lengxiaobei", "聊天ui", "webui", "web ui",
        "任务卡", "执行卡", "工作搭子", "工作达子",
    ))
    code_target_hit = bool(target_files) or product_surface_hit or any(marker in compact or marker in lowered for marker in (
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
        "max_iterations": 1 if product_surface_hit and not target_files else 2,
    }


def _is_static_intent_cleanup_request(compact: str, lowered: str) -> bool:
    static_intent = any(marker in compact or marker in lowered for marker in (
        "静态意图", "意图路由", "static intent", "deterministic intent",
    ))
    cleanup = any(marker in compact or marker in lowered for marker in (
        "清理", "收敛", "删除", "删掉", "减少", "去掉", "移除",
        "cleanup", "prune", "remove",
    ))
    return static_intent and cleanup


def _is_work_partner_reply_calibration_request(compact: str, lowered: str) -> bool:
    reply_surface = any(marker in compact or marker in lowered for marker in (
        "回复", "回答", "答复", "聊天", "工作搭子", "工作达子",
        "reply", "answer", "chat", "message",
    ))
    quality_or_partner = any(marker in compact or marker in lowered for marker in (
        "弱智", "答非所问", "不对马嘴", "不对位", "工作搭子", "工作达子",
        "解决问题", "不像", "不好", "weird", "bad",
    ))
    mutation = any(marker in compact or marker in lowered for marker in (
        "更改", "改成", "改为", "改造", "修改", "修复", "优化", "改进",
        "调整", "收紧", "校准", "fix", "patch", "improve", "update",
    ))
    return reply_surface and quality_or_partner and mutation


def _looks_like_thread_coordination_notice(text: str) -> bool:
    raw = text or ""
    coordination_surface = any(marker in raw for marker in (
        "另一个会话", "那个会话", "并行会话", "同时在工作",
        "会话名称", "线程名称", "codex_delegation",
    ))
    coordination_shape = any(marker in raw for marker in (
        "名称是", "叫", "在做", "正在", "沟通", "不妨沟通",
        "边界", "冲突", "避开", "负责",
    ))
    return coordination_surface and coordination_shape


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
        "直接改", "开始改", "现在改", "执行清理", "执行改造", "动手改", "更改",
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
