"""Pure guardrail helpers for the LLM execution loop.

The Commander runtime owns state and side effects.  This module only
answers small deterministic questions used by that runtime, such as
"did the model promise an action without doing it?" or "should the
fallback skill run text-only on round one?".
"""

from __future__ import annotations

import re
from typing import Any

from backend.core.agent_types import (
    LEGACY_FUNCTION_TOOL_CALL_RE,
    TOOL_CALL_RE,
    XML_TOOL_CALL_RE,
)
from backend.core.tool_guardrails import ToolCallGuardrailConfig


UNFULFILLED_INTENT_RE = re.compile(
    r"(?:让\s*我|我\s*(?:来|先|想|要|这就|现在|马上|继续|接着|会))"
    r"\s*(?:去|来|重新|再)?\s*"
    r"(?:搜索|查|找|搜|看看|查查|检索|检查|查看|确认|验证|计算|跑|执行|读|看|打开|获取|抓|拉|读取|调|调用)"
    r"|"
    r"(?:正确做法是|下一步是|接下来|现在|马上)"
    r"\s*(?:就|真|先|直接|去|来|重新|再)*\s*"
    r"(?:搜索|查|找|搜|检索|检查|查看|确认|验证|计算|跑|执行|读|看|打开|获取|抓|拉|读取|调|调用)"
    r"|"
    r"\b(?:let\s+me|i'?ll|i\s+will)\s+"
    r"(?:check|search|look|find|read|run|fetch|verify)\b",
    re.IGNORECASE,
)


def build_tool_guardrail_config(config: Any) -> ToolCallGuardrailConfig:
    """Map ``AgentConfig``-style knobs onto the per-turn controller."""
    return ToolCallGuardrailConfig(
        max_tools_per_batch=config.max_tools_per_batch,
        cumulative_tool_cap=config.cumulative_tool_cap,
        max_tool_calls_per_turn=config.max_tool_calls_per_turn,
        synthesize_nudge_threshold=config.synthesize_nudge_threshold,
        # Legacy gates use the same cap for all tools.
        mutating_threshold_multiplier=1.0,
    )


def strip_tool_tags(text: str) -> str:
    """Remove all supported tool-call blocks from LLM-visible text."""
    stripped = TOOL_CALL_RE.sub("", text)
    stripped = XML_TOOL_CALL_RE.sub("", stripped)
    stripped = LEGACY_FUNCTION_TOOL_CALL_RE.sub("", stripped)
    return stripped.strip()


def looks_like_unfulfilled_intent(text: str) -> bool:
    """True when text announces a tool/action step but never completes it."""
    if not text:
        return False
    for segment in _intent_segments(text):
        if not UNFULFILLED_INTENT_RE.search(segment):
            continue
        if _segment_contains_answer(segment):
            continue
        return True
    return False


def _intent_segments(text: str) -> list[str]:
    """Split assistant text into small clauses so apologies do not hide promises."""
    normalized = re.sub(r"\s+", " ", text or "").strip()
    if not normalized:
        return []
    return [
        segment.strip(" ：:，,；;")
        for segment in re.split(r"[。！？!?；;\n]+", normalized)
        if segment.strip(" ：:，,；;")
    ]


def _segment_contains_answer(segment: str) -> bool:
    """Heuristic for clauses that already contain the promised answer."""
    compact = re.sub(r"\s+", "", segment or "")
    return any(marker in compact for marker in (
        "答案是", "结论是", "结果是", "原因是", "我查到", "我找到",
        "已经查", "已经看", "已经读", "已经跑", "查完", "看完", "读完",
    ))


def looks_like_deferred_tool_offer(text: str) -> bool:
    """True when the assistant punts an available tool step to the user."""
    if not text:
        return False
    compact = re.sub(r"\s+", "", text)
    asks_permission = any(marker in compact for marker in (
        "要不要我", "你说一声我就", "需要我继续", "是否需要我",
        "我可以继续", "我可以接着", "下一步我可以", "你想往哪边走",
        "要我先", "要我现在", "要不要先", "要先做", "需要我下次",
    )) or bool(re.search(r"要我.{0,10}(跑|查|读|改|找|拆|列|整理|继续|动|执行|验证)", compact))
    if not asks_permission:
        return False
    if "要先做" in compact and "还是" in compact:
        return True
    if compact.endswith(("吗", "吗？", "吗?", "？", "?")):
        return True
    if re.search(r"(要不要我|要我(?:先|现在)?|是否需要我|需要我继续|我可以继续|我可以接着).{0,12}(跑|查|读|改|找|拆|列|整理|继续|动|执行|验证)", compact):
        return True
    if re.search(r"(要先做|先做|做).{0,8}还是", compact):
        return True
    return any(marker in text for marker in (
        "browser_fetch_text", "web_search", "web_fetch",
        "filesystem_read", "shell_readonly", "Playwright",
        "继续抓", "接着抓", "继续查", "深挖", "点开",
        "按这个框架", "把这个框架", "找出来", "拆出来", "改这块",
        "方向", "哪边走",
    ))


def should_force_text_only(
    matched_skills: list,
    user_text: str = "",
    task_contract: Any | None = None,
) -> bool:
    """Return True when the fallback skill should not be allowed tools."""
    from backend.skills import FALLBACK_SKILL_NAME

    def _name(skill: Any) -> str:
        return skill.name if hasattr(skill, "name") else skill.get("name", "")

    if getattr(task_contract, "requires_tools", False):
        return False
    if not matched_skills:
        return False
    if [_name(skill) for skill in matched_skills] != [FALLBACK_SKILL_NAME]:
        return False
    if is_action_verb_phrase(user_text or ""):
        return False
    return True


def is_action_verb_phrase(text: str) -> bool:
    """Heuristic: does the user message contain a concrete action verb?"""
    if not text:
        return False
    phrases = (
        "帮我", "看一下", "看下", "看看", "看看看", "查一下",
        "跑一下", "找一下", "改一下", "写一下", "删一下",
        "运行", "执行", "运行一下", "执行一下", "跑命令",
        "运行命令", "执行命令", "终端",
    )
    lowered = text.lower()
    for phrase in phrases:
        if phrase in text or phrase.lower() in lowered:
            return True

    verbs = (
        "看", "查", "找", "跑", "改", "写", "读", "删", "修",
        "测", "列", "搜", "抓", "分", "打", "执", "开", "关",
        "look", "check", "find", "show", "list", "run", "open",
        "fix", "write", "read", "delete", "search", "fetch",
        "test", "inspect", "analyze", "summarize", "view",
        "give", "scan",
    )
    for verb in verbs:
        if verb.isascii():
            if re.search(rf"\b{re.escape(verb)}\b", lowered):
                return True
        elif verb in text:
            return True
    return False


def is_blind_tool_batch(
    tool_calls: list[dict[str, Any]],
    reasoning_text: str,
    round_num: int,
    matched_skills: list,
) -> bool:
    """Return True if round one starts with multiple tools and no plan."""
    if round_num != 1:
        return False
    if len(tool_calls) < 2:
        return False
    if reasoning_text.strip():
        return False
    if matched_skills:
        return False
    return True
