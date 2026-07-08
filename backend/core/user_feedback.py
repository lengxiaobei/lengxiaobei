"""Shared recognition for user feedback about the assistant's work."""

from __future__ import annotations

import re


def looks_like_assistant_work_feedback(text: str) -> bool:
    """Return true when the user is critiquing the assistant, not assigning work."""
    raw = text or ""
    if not raw.strip():
        return False
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    return (
        _has_assistant_or_reply_surface(compact, lowered)
        and _has_critique_or_boundary_shape(compact, lowered)
    )


def _has_assistant_or_reply_surface(compact: str, lowered: str) -> bool:
    return any(marker in compact or marker in lowered for marker in (
        "你的",
        "你这",
        "你被",
        "你又",
        "你越",
        "你怎么",
        "你为什么",
        "你刚才",
        "让你",
        "结果你",
        "助手",
        "冷小北",
        "工作搭子",
        "工作达子",
        "agent",
        "assistant",
        "your",
        "回复",
        "回答",
        "答复",
        "对话",
        "聊天",
        "reply",
        "answer",
        "message",
        "chat",
    ))


def _has_critique_or_boundary_shape(compact: str, lowered: str) -> bool:
    return any(marker in compact or marker in lowered for marker in (
        "不对",
        "不好",
        "不合理",
        "合理吗",
        "合不合理",
        "正常吗",
        "问题",
        "无语",
        "烦",
        "离谱",
        "奇怪",
        "差",
        "弱",
        "僵硬",
        "错位",
        "答非所问",
        "驴唇不对马嘴",
        "打补丁",
        "小补丁",
        "源头",
        "乱改",
        "膨胀",
        "越修",
        "堆",
        "证据",
        "原文",
        "收起来",
        "reasonable",
        "wrong",
        "bad",
        "weird",
        "bloated",
    ))
