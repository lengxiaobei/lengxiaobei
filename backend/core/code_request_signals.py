"""Shared signals for code-maintenance requests.

These helpers classify maintenance request shapes.  They do not choose an
executor and do not create a task contract; callers decide what to do with the
signal in their own layer.
"""

from __future__ import annotations

import re


def _normal_forms(text: str) -> tuple[str, str]:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return lowered, compact


def _has_any_marker(text: str, markers: tuple[str, ...]) -> bool:
    lowered, compact = _normal_forms(text)
    return any(marker in compact or marker in lowered for marker in markers)


def looks_like_static_intent_cleanup_request(text: str) -> bool:
    """Return true for requests to reduce deterministic/static intent debt."""

    static_intent = _has_any_marker(
        text,
        (
            "静态意图",
            "意图路由",
            "static intent",
            "deterministic intent",
        ),
    )
    cleanup = _has_any_marker(
        text,
        (
            "清理",
            "收敛",
            "删除",
            "删掉",
            "减少",
            "去掉",
            "移除",
            "cleanup",
            "prune",
            "remove",
        ),
    )
    return static_intent and cleanup
