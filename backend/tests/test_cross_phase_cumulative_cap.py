"""Tests for the cross-phase cumulative per-tool cap.

The DIAGNOSE-only same-tool cap (see ``test_diagnose_phase_repeats``
and ``test_diagnose_cap_integration``) addresses one failure mode:
re-reading the same file during the investigation phase.  But the
f5e60286 trace shows the model can spread its repeats across
phases — DIAGNOSE → PLAN → EXECUTE — and the DIAGNOSE cap never
fires.  ``check_stuck`` warns at 6 cumulative calls but the model
ignores the warning.  This file pins the new structural lever:

  - ``RunState.cross_phase_cumulative_overuse(max_calls=4)``
    returns a {tool: count} dict for any tool that has hit the
    cap, in any phase.  Semantics: "max_calls=4" means 4 calls
    are allowed, the 5th is refused.
  - ``Commander``'s main loop REFUSES such calls (warn once,
    break with a fallback summary on the 2nd offense) just like
    the DIAGNOSE gate.

The cap is intentionally lower than ``check_stuck``'s 6 and
higher than the DIAGNOSE cap's 3: it's the middle ground for
tools the model hammers across the whole turn.
"""

from __future__ import annotations

import json
import logging

import pytest

from backend.core.agent_types import AgentConfig, Phase, RunState
from backend.core.commander import Commander


# ── RunState helper ───────────────────────────────────────────


def test_cross_phase_cap_returns_none_below_threshold():
    """A tool called fewer than 4 times is not over the cap."""
    state = RunState(phase=Phase.PLAN)
    state.record_tool_call("filesystem_read", {"path": "a.py"}, ok=True)
    state.record_tool_call("filesystem_read", {"path": "b.py"}, ok=True)
    assert state.cross_phase_cumulative_overuse(max_calls=4) is None


def test_cross_phase_cap_returns_dict_at_threshold():
    """4 calls in history → tool surfaces in the overuse dict,
    regardless of phase.  The cap means "4 allowed, 5th refused"
    — once a tool is at-or-above the cap, the next call is the
    refused one."""
    state = RunState(phase=Phase.EXECUTE)
    for p in ("a.py", "b.py", "c.py", "d.py"):
        state.record_tool_call("filesystem_read", {"path": p}, ok=True)
    overuse = state.cross_phase_cumulative_overuse(max_calls=4)
    assert overuse == {"filesystem_read": 4}


def test_cross_phase_cap_works_in_every_phase():
    """Unlike ``diagnose_phase_repeats`` (DIAGNOSE-only), this
    rule fires in PLAN, EXECUTE, VERIFY, and REFLECT too — the
    exact gap f5e60286 exposed."""
    for phase in (Phase.PLAN, Phase.EXECUTE, Phase.VERIFY, Phase.REFLECT):
        state = RunState(phase=phase)
        for _ in range(4):
            state.record_tool_call("shell_readonly", {}, ok=True)
        overuse = state.cross_phase_cumulative_overuse(max_calls=4)
        assert overuse == {"shell_readonly": 4}, f"failed in phase {phase}"


def test_cross_phase_cap_aggregates_multiple_overused_tools():
    """If two tools each hit the cap, both surface — the gate
    can refuse the whole batch in one go."""
    state = RunState(phase=Phase.EXECUTE)
    for _ in range(4):
        state.record_tool_call("filesystem_read", {}, ok=True)
    for _ in range(5):
        state.record_tool_call("code_search", {}, ok=True)
    overuse = state.cross_phase_cumulative_overuse(max_calls=4)
    assert overuse == {"filesystem_read": 4, "code_search": 5}


def test_cross_phase_cap_respects_custom_threshold():
    """Lowering max_calls tightens the cap (smoke check that the
    threshold is wired through, not hardcoded)."""
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)
    assert state.cross_phase_cumulative_overuse(max_calls=2) == {"list_files": 2}
    assert state.cross_phase_cumulative_overuse(max_calls=3) is None


def test_cross_phase_cap_empty_history_returns_none():
    state = RunState(phase=Phase.DIAGNOSE)
    assert state.cross_phase_cumulative_overuse(max_calls=4) is None


# ── Commander integration helpers ────────────────────────────


def _make_cmd():
    """Bare-bones Commander.  We only need the gate's reads."""
    cmd = Commander.__new__(Commander)
    cmd.config = AgentConfig()  # cumulative_tool_cap=4 default
    cmd.logger = logging.getLogger("test")
    cmd._matched_skills = []
    cmd._fallback_reply_from_tool_observations = (
        Commander._fallback_reply_from_tool_observations.__get__(cmd)
    )
    return cmd


def _drive_one_round(cmd, state, llm_response, executed):
    """Replicate the cross-phase gate slice of the main loop.

    Returns ``"continue"`` if refused (model gets a warning,
    loops), ``"break"`` if the gate forces a final reply, or
    ``"execute"`` if the gate allows the tool to run.
    """
    from backend.core.agent_types import XML_TOOL_CALL_RE

    calls = XML_TOOL_CALL_RE.findall(llm_response)
    tool_calls = [{"name": n.strip(), "args": json.loads(a.strip())}
                  for n, a in calls]

    state.conversation.append({"role": "assistant", "content": llm_response})

    overused_global = state.cross_phase_cumulative_overuse(
        max_calls=cmd.config.cumulative_tool_cap
    )
    if overused_global:
        batch_has_refused = any(
            tc["name"] in overused_global for tc in tool_calls
        )
        if batch_has_refused:
            for tc in tool_calls:
                state.record_tool_call(tc["name"], tc["args"], ok=False)
            if getattr(state, "_cumulative_warned", False):
                names = ", ".join(f"{n}({c}次)" for n, c in overused_global.items())
                state.final_reply = (
                    f"工具调用陷入重复：{names} 超过本轮上限 "
                    f"({cmd.config.cumulative_tool_cap} 次)。"
                    "模型未能收敛。基于当前工具结果给出最简摘要：\n\n"
                    f"{cmd._fallback_reply_from_tool_observations(state.tool_observations)}"
                ).strip()
                return "break"
            state._cumulative_warned = True
            state.conversation.append({
                "role": "user",
                "content": (
                    f"⚠️ 工具累计调用超限："
                    f"{', '.join(f'{n}({c}次)' for n, c in overused_global.items())}。"
                    "本次调用被拒绝。请换工具 / 改用其他方式 / 直接基于已有"
                    "工具结果用中文给出最终答案。若再次尝试同一工具，loop"
                    "将强制收尾。"
                ),
            })
            return "continue"

    for tc in tool_calls:
        executed.append(tc["name"])
        state.record_tool_call(tc["name"], tc["args"], ok=True)
    return "execute"


# ── 1st refusal: warn + continue, tool NOT executed ───────────


def test_cap_refuses_fifth_call_of_same_tool_in_plan_phase():
    """Four filesystem_read already recorded.  Model emits a
    5th → the gate refuses it, the tool is NOT added to
    ``executed``, and a warning lands in the conversation."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    for p in ("a.py", "b.py", "c.py", "d.py"):
        state.record_tool_call("filesystem_read", {"path": p}, ok=True)
    state.tool_observations.append({
        "tool": "filesystem_read",
        "args": {"path": "a.py"},
        "result": {"ok": True, "content": "x"},
    })

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>filesystem_read</tool_name>'
        '<args>{"path": "e.py"}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    assert outcome == "continue"
    assert executed == [], "tool must not be executed"
    assert state._cumulative_warned is True
    last_user = [m for m in state.conversation if m["role"] == "user"][-1]
    assert "filesystem_read" in last_user["content"]
    assert "拒绝" in last_user["content"]
    # The refused call is recorded (ok=False) so the count keeps climbing
    assert state.tool_call_history[-1] == (
        "filesystem_read", state.tool_call_history[-1][1], False
    )
    assert state.final_reply == ""


# ── 2nd refusal: break with fallback ──────────────────────────


def test_cap_breaks_on_second_refusal():
    """After the gate warns once, the model still emits an
    over-cap tool → the gate breaks with a fallback summary."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.EXECUTE)
    # 4 prior → at the cap; warned flag set
    for _ in range(4):
        state.record_tool_call("shell_readonly", {}, ok=True)
    state._cumulative_warned = True
    state.tool_observations.append({
        "tool": "shell_readonly",
        "args": {},
        "result": {"stdout": "ok"},
    })

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>shell_readonly</tool_name>'
        '<args>{"command": ["ls"]}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    assert outcome == "break"
    assert state.final_reply != ""
    assert "shell_readonly" in state.final_reply
    assert "上限" in state.final_reply
    assert executed == []


# ── Happy path: under the cap, gate does not fire ─────────────


def test_cap_allows_up_to_four_calls_per_tool():
    """The boundary: with exactly 3 prior calls (under the cap
    of 4), the 4th call is allowed.  Legitimate complex work
    that legitimately needs the same tool 4 times is not
    punished."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    for _ in range(3):
        state.record_tool_call("list_files", {}, ok=True)

    executed: list[str] = []
    outcome = _drive_one_round(
        cmd, state,
        '<tool_call><tool_name>list_files</tool_name><args>{}</args></tool_call>',
        executed,
    )
    assert outcome == "execute"
    assert executed == ["list_files"]


# ── Atomic refuse of the whole batch ──────────────────────────


def test_cap_refuses_whole_batch_atomically():
    """A batch with one overused tool + one normal tool — the
    gate refuses the WHOLE batch.  The normal tool does not get
    to slip through alongside the overused one."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    for _ in range(4):
        state.record_tool_call("filesystem_read", {}, ok=True)

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>filesystem_read</tool_name><args>{}</args></tool_call>'
        '<tool_call><tool_name>code_search</tool_name>'
        '<args>{"pattern": "foo"}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    assert outcome == "continue"
    assert executed == []


# ── Coexistence with DIAGNOSE gate ────────────────────────────


def test_cap_takes_over_in_execute_when_diagnose_gate_no_longer_fires():
    """DIAGNOSE gate is phase-gated.  Once we're in EXECUTE, only
    the cross-phase cap is in play.  This test simulates the
    realistic f5e60286 timeline: 4 reads spread across earlier
    phases, then a 5th in EXECUTE — the DIAGNOSE gate is silent
    in EXECUTE so the cross-phase cap is the one that catches
    it."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.EXECUTE)  # already past DIAGNOSE
    for _ in range(4):
        state.record_tool_call("filesystem_read", {"path": "x"}, ok=True)
    state.tool_observations.append({
        "tool": "filesystem_read",
        "args": {"path": "x"},
        "result": {"ok": True},
    })

    executed: list[str] = []
    outcome = _drive_one_round(
        cmd, state,
        '<tool_call><tool_name>filesystem_read</tool_name>'
        '<args>{"path": "y"}</args></tool_call>',
        executed,
    )

    assert outcome == "continue"
    assert executed == []


# ── Config field exists ───────────────────────────────────────


def test_agent_config_exposes_cumulative_tool_cap():
    cfg = AgentConfig()
    assert cfg.cumulative_tool_cap == 4
    cfg2 = AgentConfig(cumulative_tool_cap=3)
    assert cfg2.cumulative_tool_cap == 3
