"""Planning extractors for code work and failure recovery."""

from __future__ import annotations

import re
from typing import Any

from backend.core.code_request_signals import looks_like_static_intent_cleanup_request
from backend.core.task_contract import TaskContract
from backend.core.task_interpreter import (
    infer_task_contract,
    looks_like_planning_or_advice_only_request,
    looks_like_thread_coordination_notice,
)
from backend.core.text_parsing import extract_labeled_line, split_labeled_values


def extract_code_engineer_task(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    if looks_like_thread_coordination_notice(raw):
        return None
    if looks_like_planning_or_advice_only_request(raw):
        return None
    mutation_hit = any(marker in compact or marker in lowered for marker in (
        "修改", "修复", "修一下", "改一下", "改成", "改为", "改造", "重构", "实现",
        "更改", "添加", "增加", "删除", "删掉", "接入", "配置", "优化",
        "补上", "补一个", "清理", "清理代码", "删代码", "改代码",
        "fix", "patch", "edit", "refactor", "implement", "update",
        "add", "remove", "delete", "wire", "integrate",
    ))
    target_files = extract_code_target_files(raw)
    if looks_like_static_intent_cleanup_request(raw):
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
    if _is_reply_surface_repair_request(compact, lowered):
        return {
            "task": (
                "校准冷小北普通回复出口，只做一个最小可验证改动："
                "用户明确要求改冷小北的回复/聊天表现时，优先从 chat_turn 和 task_interpreter 源头修，"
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


def _is_reply_surface_repair_request(compact: str, lowered: str) -> bool:
    product_subject = any(marker in compact or marker in lowered for marker in (
        "冷小北", "lengxiaobei", "助手", "agent",
    ))
    reply_surface = any(marker in compact or marker in lowered for marker in (
        "回复", "回答", "答复", "聊天", "对话", "普通回复",
        "reply", "answer", "chat", "message", "conversation",
    ))
    mutation = any(marker in compact or marker in lowered for marker in (
        "更改", "改成", "改为", "改造", "修改", "修复", "优化", "改进",
        "调整", "收紧", "校准", "fix", "patch", "improve", "update",
    ))
    return product_subject and reply_surface and mutation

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
