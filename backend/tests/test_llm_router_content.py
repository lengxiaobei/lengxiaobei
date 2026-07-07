from __future__ import annotations

from backend.core.llm.router import _strip_reasoning_tags


def test_strip_reasoning_tags_from_minimax_content() -> None:
    assert _strip_reasoning_tags("<think>secret reasoning</think>\n\n可用") == "可用"


def test_strip_reasoning_tags_keeps_plain_content() -> None:
    assert _strip_reasoning_tags("正常回复") == "正常回复"
