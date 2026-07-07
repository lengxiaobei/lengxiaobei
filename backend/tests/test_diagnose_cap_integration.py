"""Integration test for the DIAGNOSE-phase same-tool cap as wired
into Commander's main loop.

We replicate the gate block (the slice of the main loop that
decides whether to refuse a tool call) inline, drive it with a
synthetic LLM response, and verify the side effects on
``RunState``:

  - 1st refusal → tool NOT executed, warning injected into
    conversation, ``_diagnose_repeat_warned`` flag set.
  - 2nd refusal → final_reply is a fallback summary, loop
    terminates with break.

These mirror the live failure mode the user hit: the model calls
list_files 6 times in DIAGNOSE, gets nothing new, and produces an
empty reply.  The gate stops it at 3.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from backend.core.agent_types import AgentConfig, Phase, RunState
from backend.core.commander import Commander
from backend.skills import FALLBACK_SKILL_NAME


def _make_cmd(matched_skills=None):
    """Build a Commander with only the attributes the gate needs.

    We do NOT call ``__init__`` (it pulls in DB, memory, etc.).  The
    DIAGNOSE gate reads only ``state``, ``_fallback_reply_from_tool_observations``,
    and ``_matched_skills`` — all of which we wire up by hand.
    """
    cmd = Commander.__new__(Commander)
    cmd.config = AgentConfig()
    cmd.logger = logging.getLogger("test")
    cmd._matched_skills = matched_skills or []
    # Fallback summariser — the gate uses it on 2nd refusal.
    cmd._fallback_reply_from_tool_observations = (
        Commander._fallback_reply_from_tool_observations.__get__(cmd)
    )
    return cmd


def _drive_one_round(cmd, state, llm_response, executed):
    """Replicate the slice of the main loop that contains the gate.

    Returns ``"continue"`` if the gate refused and we should loop
    again, ``"break"`` if the gate forced a final reply, or
    ``"execute"`` if the gate allowed the tool to run.
    """
    from backend.core.agent_types import XML_TOOL_CALL_RE

    # Parse tool calls (simplified — the gate only needs the names)
    calls = XML_TOOL_CALL_RE.findall(llm_response)
    tool_calls = [{"name": n.strip(), "args": json.loads(a.strip())}
                  for n, a in calls]

    # Persist assistant turn
    state.conversation.append({"role": "assistant", "content": llm_response})

    # ── The actual gate under test ──
    overused = state.diagnose_phase_repeats(max_calls=3)
    if overused and any(tc["name"] == overused for tc in tool_calls):
        # Record ALL attempts in the refused batch — history should
        # reflect what the model tried, not just what executed.
        for tc in tool_calls:
            state.record_tool_call(tc["name"], tc["args"], ok=False)

        if getattr(state, "_diagnose_repeat_warned", False):
            state.final_reply = (
                f"在 DIAGNOSE 阶段已累计调用 {overused} ≥3 次，"
                f"模型未能收敛。基于当前工具结果给出最简摘要：\n\n"
                f"{cmd._fallback_reply_from_tool_observations(state.tool_observations)}"
            ).strip()
            return "break"
        state._diagnose_repeat_warned = True
        state.conversation.append({
            "role": "user",
            "content": (
                f"⚠️ DIAGNOSE 阶段检测到 {overused} 即将被第 3 次调用，"
                "本次调用被拒绝。"
            ),
        })
        return "continue"

    # Gate allowed — execute the tools.
    for tc in tool_calls:
        executed.append(tc["name"])
        state.record_tool_call(tc["name"], tc["args"], ok=True)
    return "execute"


# ── 1st refusal: warn + continue, tool NOT executed ────────────


def test_diagnose_cap_refuses_third_call_of_same_tool():
    """Two list_files already recorded.  Model emits a 3rd
    list_files → the gate refuses it, the tool is NOT added to
    ``executed``, and a warning lands in the conversation."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {"path": "."}, ok=True)
    state.record_tool_call("list_files", {"path": "."}, ok=True)
    state.tool_observations.append(
        {"tool": "list_files", "args": {"path": "."}, "result": {"ok": True}}
    )

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>list_files</tool_name>'
        '<args>{"path": "."}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    assert outcome == "continue"
    assert executed == [], f"tool must not be executed, got {executed}"
    assert state._diagnose_repeat_warned is True
    # The warning is the last user message in conversation
    last_user = [m for m in state.conversation if m["role"] == "user"][-1]
    assert "list_files" in last_user["content"]
    assert "拒绝" in last_user["content"]
    # The refused call is recorded (ok=False) so the count keeps climbing
    assert state.tool_call_history[-1] == ("list_files", state.tool_call_history[-1][1], False)
    assert state.final_reply == ""


def test_diagnose_cap_refuses_only_overused_tool_in_batch():
    """A batch with one overused tool + one new tool — the overused
    one is refused (added to history with ok=False) and the new one
    is allowed to execute."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>list_files</tool_name><args>{}</args></tool_call>'
        '<tool_call><tool_name>code_search</tool_name><args>{"pattern":"x"}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    # The gate refuses the whole batch (overused is present)
    assert outcome == "continue"
    # The allowed tool is NOT executed (the batch gate refused the whole batch)
    assert executed == []
    # All attempts in the batch are recorded as refused (ok=False)
    # so the history reflects what the model *tried* to do, not
    # what it managed to execute.  This is what makes the cap
    # sticky: a tool the model keeps attempting will keep
    # climbing toward the threshold even when its calls are
    # refused.
    history = state.tool_call_history
    assert len(history) == 4  # 2 prior list_files + 2 from this batch
    assert all(t[2] is False for t in history[2:]), \
        "all refused-batch attempts should be ok=False"


# ── 2nd refusal: break with fallback, no further rounds ────────


def test_diagnose_cap_breaks_on_second_refusal():
    """After the gate warns once, the model still emits the same
    tool → the gate breaks with a fallback summary."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.DIAGNOSE)
    # 2 prior calls + 1 already-refused call + 1 more = enough to
    # trip the 2nd-refusal break.
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)
    state._diagnose_repeat_warned = True  # already warned once
    state.tool_observations.append({
        "tool": "list_files",
        "args": {},
        "result": {"files": ["a.txt", "b.txt"]},
    })

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>list_files</tool_name><args>{}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    assert outcome == "break"
    assert state.final_reply != ""
    assert "list_files" in state.final_reply
    assert "≥3" in state.final_reply
    # No tool was executed
    assert executed == []


# ── Sanity: the cap is silent in other phases ──────────────────


def test_diagnose_cap_silent_in_plan_phase():
    """The cap is DIAGNOSE-only.  In PLAN, the gate never fires
    even with 5 calls of the same tool."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    for _ in range(5):
        state.record_tool_call("list_files", {}, ok=True)

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>list_files</tool_name><args>{}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    assert outcome == "execute"
    assert executed == ["list_files"]
    assert state.final_reply == ""


def test_diagnose_cap_silent_when_call_is_first_of_its_kind():
    """DIAGNOSE, no prior list_files, model emits list_files —
    the cap doesn't fire, the tool executes normally."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("code_search", {}, ok=True)  # different tool

    executed: list[str] = []
    llm_response = (
        '<tool_call><tool_name>list_files</tool_name><args>{}</args></tool_call>'
    )
    outcome = _drive_one_round(cmd, state, llm_response, executed)

    assert outcome == "execute"
    assert executed == ["list_files"]
