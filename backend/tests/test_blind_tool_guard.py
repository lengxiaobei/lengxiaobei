"""Tests for the "blind tool batch" guard.

When the model leaps into 2+ tool calls on round 1 with no visible
reasoning and no skill in front of it, it's fishing.  The guard
detects this pattern and the loop injects a plan-first prompt
instead of letting the tools run.
"""

from __future__ import annotations

from backend.core.commander import Commander


def _tc(name: str, args: dict | None = None) -> dict:
    return {"name": name, "args": args or {}}


def test_guard_triggers_on_two_tools_no_text_round_1():
    """The exact failure pattern: round 1, 2 tools, no plan text,
    no skill.  Must return True."""
    assert Commander._is_blind_tool_batch(
        tool_calls=[_tc("list_files"), _tc("code_search")],
        reasoning_text="",
        round_num=1,
        matched_skills=[],
    ) is True


def test_guard_triggers_with_whitespace_only_reasoning():
    """Newlines and spaces count as 'no plan'."""
    assert Commander._is_blind_tool_batch(
        tool_calls=[_tc("list_files"), _tc("list_files")],
        reasoning_text="   \n\n  ",
        round_num=1,
        matched_skills=[],
    ) is True


def test_guard_skips_when_only_one_tool():
    """A single tool is fine — the model might have a clear next
    step in mind.  Don't trigger the guard."""
    assert Commander._is_blind_tool_batch(
        tool_calls=[_tc("shell_readonly")],
        reasoning_text="",
        round_num=1,
        matched_skills=[],
    ) is False


def test_guard_skips_when_model_wrote_a_plan():
    """If the model emitted even one sentence of reasoning alongside
    its tool calls, let it run.  The guard is for BLIND batches."""
    assert Commander._is_blind_tool_batch(
        tool_calls=[_tc("list_files"), _tc("code_search")],
        reasoning_text="我先看目录结构再搜代码",
        round_num=1,
        matched_skills=[],
    ) is False


def test_guard_skips_after_round_1():
    """Round 2+ means the model has shown it can think.  Don't
    re-prompt; the per-turn tool budget (test_chat_tool_budget.py)
    handles escalation from there."""
    assert Commander._is_blind_tool_batch(
        tool_calls=[_tc("list_files"), _tc("list_files")],
        reasoning_text="",
        round_num=2,
        matched_skills=[],
    ) is False


def test_guard_skips_when_skill_matched():
    """If a SKILL.md matched, the playbook already gave the model
    a procedure.  Blind-batch detection is for the no-skill case."""
    assert Commander._is_blind_tool_batch(
        tool_calls=[_tc("web_fetch"), _tc("web_fetch")],
        reasoning_text="",
        round_num=1,
        matched_skills=[{"name": "weather"}],
    ) is False


def test_plan_first_prompt_is_chinese_and_actionable():
    """The nudge should recover from blind tools without public templates."""
    msg = Commander.plan_first_prompt()
    assert "直接调用" in msg
    assert "卡点" in msg
    assert "理解/计划/需要的输入" in msg
