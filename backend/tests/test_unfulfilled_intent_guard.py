"""Tests for the "intent without action" guard.

Failure mode the user hit in production (lengxiaobei trace 991d2f2a):

    [user]  提供下新架构的文档
    [assistant]  **理解：** 你想看重构后的新架构文档
                **计划：** 搜索桌面和项目目录中是否有新架构相关的文档
                **需要的输入：** 无
                让我搜索一下新架构文档：

The assistant announced a plan but never executed it — no tool call,
no follow-up.  The conversation just ended with a colon.  The system
prompt already says not to do this; the model ignores it; so we
enforce it structurally via ``Commander._looks_like_unfulfilled_intent``
+ a one-shot re-prompt in ``_run_llm_loop_inner``.
"""

from __future__ import annotations

from backend.core.commander import Commander


# ── Pattern detection ──────────────────────────────────────────


def test_detects_chinese_let_me_search():
    assert Commander._looks_like_unfulfilled_intent(
        "让我搜索一下新架构文档"
    ) is True


def test_detects_chinese_let_me_colon():
    """The exact failure-mode shape: text ends with a Chinese colon."""
    assert Commander._looks_like_unfulfilled_intent(
        "让我搜索一下新架构文档："
    ) is True


def test_detects_chinese_let_me_check():
    assert Commander._looks_like_unfulfilled_intent(
        "让我查一下这个"
    ) is True


def test_detects_wolai_lai_run():
    """我来 + action verb (not 让我)."""
    assert Commander._looks_like_unfulfilled_intent(
        "我来跑一下命令"
    ) is True


def test_detects_woxian_see_first():
    """我先 + action verb."""
    assert Commander._looks_like_unfulfilled_intent(
        "我先看看日志"
    ) is True


def test_detects_english_let_me_check():
    assert Commander._looks_like_unfulfilled_intent(
        "Let me check the file"
    ) is True


def test_detects_english_ill_search():
    assert Commander._looks_like_unfulfilled_intent(
        "I'll search for it"
    ) is True


def test_detects_english_i_will_run():
    assert Commander._looks_like_unfulfilled_intent(
        "I will run the test suite"
    ) is True


def test_detects_apology_then_empty_search_promise():
    assert Commander._looks_like_unfulfilled_intent(
        "抱歉，前面几轮回复没读懂你要什么——你要的是原文 + 讲清影响对吧，我这就去查，按这个格式重新整理。"
    ) is True


def test_detects_multiline_empty_research_promise():
    assert Commander._looks_like_unfulfilled_intent(
        "你说得对，我刚才答偏了。\n\n我现在重新查，按“原文摘要 + 影响”格式给你5条。"
    ) is True


def test_detects_correct_approach_empty_action_tail():
    assert Commander._looks_like_unfulfilled_intent(
        "正确做法是现在就真去查一下："
    ) is True


# ── Negative cases (must NOT trigger) ─────────────────────────


def test_does_not_match_greeting():
    assert Commander._looks_like_unfulfilled_intent("你好") is False


def test_does_not_match_question():
    """A bare question — no intent verb — must never trigger."""
    assert Commander._looks_like_unfulfilled_intent(
        "北京今天天气怎么样"
    ) is False


def test_does_not_match_narrative_intent():
    """「我先说一下背景」 — 我先 + 说 is not in our action-verb list."""
    assert Commander._looks_like_unfulfilled_intent(
        "我先说一下背景，我们去年就开始重构了"
    ) is False


def test_does_not_match_completion():
    """A finished sentence, even with 'let me' inside, is fine."""
    assert Commander._looks_like_unfulfilled_intent(
        "让我看看...答案是 42。"
    ) is False


def test_does_not_match_completed_research_sentence():
    assert Commander._looks_like_unfulfilled_intent(
        "我已经查完，结论是这 5 条最值得看。"
    ) is False


def test_does_not_match_english_let_me_know():
    """'Let me know if you need more' — 'know' isn't an action verb."""
    assert Commander._looks_like_unfulfilled_intent(
        "Let me know if you need more"
    ) is False


def test_does_not_match_past_tense():
    """Past tense is not a forward-looking announcement."""
    assert Commander._looks_like_unfulfilled_intent(
        "I checked the logs and found nothing"
    ) is False


def test_does_not_match_empty():
    assert Commander._looks_like_unfulfilled_intent("") is False


def test_does_not_match_paragraph_break_with_answer():
    """Multi-paragraph answer that contains a 'let me' phrase."""
    text = (
        "Let me think about this.\n\n"
        "The answer is 42, based on the formula x = 6 * 7."
    )
    assert Commander._looks_like_unfulfilled_intent(text) is False
