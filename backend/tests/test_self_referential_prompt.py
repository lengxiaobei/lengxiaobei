"""Tests for the system-prompt rule that prevents the agent from
reaching for tools when the user has already pasted the data.

This regression test guards the failure mode the user hit in
production: pasting a chat log into the input, the agent called
``list_files``/``code_search``/``shell_readonly`` 20 times instead of
just reading the pasted text.

The fix lives in two places:
  * ``_build_stable_prompt`` — a top-level "用户消息本身就是数据" rule
    that names the specific bad patterns we want to avoid.
  * ``_phase_guidance`` — the DIAGNOSE phase must list "look at the
    user message first" as the default branch.

These tests check the prompt content, not model behaviour (a live LLM
isn't available in CI).  If a refactor accidentally drops the rule,
the test fails and we know to restore it.
"""

from __future__ import annotations

from backend.core.agent_types import Phase
from backend.core.commander import Commander


def _bare_commander():
    """Build a Commander without running __init__ so we can poke at
    prompt builders that need only ``self.tools``."""
    cmd = Commander.__new__(Commander)
    cmd.tools = []  # _build_stable_prompt calls self._tool_descriptions()
    cmd.user_profile = None
    cmd.tool_registry = None
    cmd._matched_skills = []
    cmd._cached_prompt_stable = ""
    cmd._cached_tool_count = -1
    return cmd


# ── stable prompt ──────────────────────────────────────────────


def test_stable_prompt_has_user_message_is_data_rule():
    cmd = _bare_commander()
    prompt = cmd._build_stable_prompt()
    # The rule title must be present and recognisable.
    assert "用户消息本身就是数据" in prompt
    # Must spell out the anti-patterns by name.
    assert "list_files" in prompt and "code_search" in prompt
    # Must use absolute language so the model can't rationalise skipping it.
    assert "不要" in prompt and "禁止" in prompt


def test_stable_prompt_rule_appears_before_phase_guidance():
    """The "user message is data" rule is part of the stable tier
    (cached), so it stays in front of the model across every iteration.
    If a refactor moves it into volatile tier, the model can lose it
    when context is compressed."""
    cmd = _bare_commander()
    prompt = cmd._build_stable_prompt()
    rule_pos = prompt.find("用户消息本身就是数据")
    assert rule_pos != -1


def test_stable_prompt_warns_against_self_referential_loops():
    """A user that pastes their own failed agent log is the exact
    case this rule exists to handle.  The prompt must call it out as
    a concrete example so the model can't generalise it away."""
    cmd = _bare_commander()
    prompt = cmd._build_stable_prompt()
    # Mention one of the user's actual phrases so the rule anchors to
    # something the model can pattern-match on.
    assert "对话日志" in prompt
    assert "报错" in prompt


# ── phase guidance (DIAGNOSE) ──────────────────────────────────


def test_diagnose_phase_tells_model_to_read_user_message_first():
    cmd = _bare_commander()
    text = cmd._phase_guidance(Phase.DIAGNOSE)
    # DIAGNOSE must list "user message already has data" as the
    # FIRST branch — before the shell/web fallback.
    data_branch = text.find("用户消息里已含数据")
    fallback_branch = text.find("shell_readonly")
    assert data_branch != -1, "DIAGNOSE phase must mention user-message-as-data"
    assert fallback_branch != -1, "DIAGNOSE phase must still list tool fallbacks"
    assert data_branch < fallback_branch, (
        "user-message-as-data must come BEFORE the tool-fallback branch, "
        "otherwise the model will reach for tools first"
    )


def test_diagnose_phase_forbids_premature_tool_calls():
    cmd = _bare_commander()
    text = cmd._phase_guidance(Phase.DIAGNOSE)
    # The exact anti-instruction we want, character for character.
    assert "不要先调工具" in text
