"""Known local-document shortcut routing.

This module handles the narrow case where the user asks to see a known
project document.  The commander should not ask the LLM to "search" for a
document that already has a stable path in the repository.
"""

from __future__ import annotations

from pathlib import Path
import re

LocalDocShortcut = tuple[
    str,
    str,
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
]


# Each entry: (label, path, doc_keywords_cn, intent_keywords_cn,
# doc_keywords_en, intent_keywords_en).  Both a doc keyword and an intent
# keyword must match for the shortcut to fire, so a bare question like
# "执行内核是什么" still goes to the LLM.
LOCAL_DOC_SHORTCUTS: list[LocalDocShortcut] = [
    (
        "执行内核重构方案",
        "docs/EXECUTION-KERNEL-REBUILD.md",
        ("新架构", "架构文档", "重构后", "新架构文档", "架构笔记", "执行内核", "重构方案"),
        ("提供", "给我", "看下", "看看", "看", "写一下", "写个", "文档", "笔记", "方案"),
        ("architecture doc", "arch doc", "new architecture", "execution kernel"),
        ("show", "provide", "give", "doc", "write", "plan"),
    ),
    (
        "项目清理审计",
        "docs/PRUNE-AUDIT.md",
        ("清理审计", "删除清单", "保留删除", "无用代码", "项目边界"),
        ("提供", "给我", "看下", "看看", "看", "文档", "清单"),
        ("prune audit", "delete list", "project boundary"),
        ("show", "provide", "give", "doc", "list"),
    ),
]


# Chinese markers use substring matching because CJK text has no reliable word
# boundaries.  English markers use word boundaries so "show" does not trip on
# "how" as a substring.
DOC_QUESTION_MARKERS_CN = (
    "是什么",
    "怎么样",
    "怎么",
    "如何",
    "多少",
    "为什么",
    "吗",
    "哪个",
    "哪些",
    "区别",
)
DOC_QUESTION_MARKERS_EN_RE = re.compile(
    r"\b(?:what|why|how|which|where|when|difference)\b|[?？]",
    re.IGNORECASE,
)


def is_doc_question(text: str) -> bool:
    """Return true when text asks about a doc topic instead of requesting it."""
    if not text:
        return False
    if any(marker in text for marker in DOC_QUESTION_MARKERS_CN):
        return True
    return DOC_QUESTION_MARKERS_EN_RE.search(text) is not None


def check_local_doc(
    compact: str,
    norm: str,
    *,
    shortcuts: list[LocalDocShortcut] | None = None,
) -> tuple[str, str] | None:
    """Return ``(label, file_path)`` for a known local-doc request.

    ``compact`` and ``norm`` are lowercased internally so callers and tests do
    not need to pre-normalize the text.
    """
    compact = compact.lower()
    norm = norm.lower()
    for label, path, doc_cn, intent_cn, doc_en, intent_en in shortcuts or LOCAL_DOC_SHORTCUTS:
        doc_hit = (
            any(keyword in compact for keyword in doc_cn)
            or any(keyword in norm for keyword in doc_en)
        )
        if not doc_hit:
            continue
        if is_doc_question(compact) or is_doc_question(norm):
            continue
        path_lc = path.lower()
        path_literal = (
            path_lc in compact
            or path_lc.replace("/", " ") in compact
            or path_lc.split("/")[-1] in compact
        )
        intent_hit = (
            any(keyword in compact for keyword in intent_cn)
            or any(keyword in norm for keyword in intent_en)
        )
        if intent_hit or path_literal:
            if not Path(path).expanduser().is_file():
                continue
            return (label, path)
    return None
