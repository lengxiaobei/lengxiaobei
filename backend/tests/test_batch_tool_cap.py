"""Tests for the per-batch tool-call cap.

A model that matches code_engineer (or any real skill) can emit
10+ tool calls in a single response.  The cross-phase cumulative
cap only fires at the 5th call of any one tool, by which point
the burst has already started.  This file pins a structural
lever that runs first: any batch larger than
``max_tools_per_batch`` is split — the first N are kept, the
overflow is refused with a strong warning, and the model is
forced to plan in smaller chunks.

The cap is a one-shot nudge per turn (warned flag), not a
repeating gate: the model is expected to learn from the
warning and reduce batch size on the next round.  If it
keeps emitting huge batches, the cumulative cap and the
per-turn budget catch it from a different angle.
"""

from __future__ import annotations

import json
import logging

import pytest

from backend.core.agent_types import AgentConfig, Phase, RunState
from backend.core.commander import Commander


# ── Config field exists ───────────────────────────────────────


def test_agent_config_exposes_max_tools_per_batch():
    cfg = AgentConfig()
    assert cfg.max_tools_per_batch == 4
    cfg2 = AgentConfig(max_tools_per_batch=6)
    assert cfg2.max_tools_per_batch == 6


# ── Gate helper: re-implement the gate slice and verify ────────


def _make_cmd():
    cmd = Commander.__new__(Commander)
    cmd.config = AgentConfig()  # max_tools_per_batch=4 default
    cmd.logger = logging.getLogger("test")
    cmd._matched_skills = []
    cmd._fallback_reply_from_tool_observations = (
        Commander._fallback_reply_from_tool_observations.__get__(cmd)
    )
    return cmd


def _drive_one_round(cmd, state, tool_calls):
    """Replicate the per-batch cap slice of the main loop.

    Mutates ``tool_calls`` in place (truncating to
    ``max_tools_per_batch`` if necessary).  Returns
    ``"continue"`` if the gate refused and the model should loop,
    ``"execute"`` otherwise.
    """
    if (
        len(tool_calls) > cmd.config.max_tools_per_batch
        and not getattr(state, "_batch_cap_warned", False)
    ):
        kept = tool_calls[: cmd.config.max_tools_per_batch]
        refused = tool_calls[cmd.config.max_tools_per_batch :]
        refused_names = sorted({tc["name"] for tc in refused})
        for tc in refused:
            state.record_tool_call(tc["name"], tc["args"], ok=False)
        state._batch_cap_warned = True
        state.conversation.append({
            "role": "user",
            "content": (
                f"⚠️ 单轮工具调用数量超限：本次 response 含 "
                f"{len(tool_calls) + 0} 个 tool_call，超过上限 "
                f"{cmd.config.max_tools_per_batch}。"
                f"仅前 {len(kept)} 个会被执行；"
                f"{'/'.join(refused_names) or '其余'} 已被拒绝。"
            ),
        })
        tool_calls.clear()
        tool_calls.extend(kept)
        return "continue"
    return "execute"


# ── 1st burst: gate fires, overflow refused ────────────────────


def test_batch_cap_truncates_oversized_batch():
    """6 calls emitted, cap=4 → first 4 kept, last 2 refused."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    state.tool_observations.append({
        "tool": "filesystem_read", "args": {}, "result": {"ok": True},
    })
    tool_calls = [
        {"name": "filesystem_read", "args": {"path": f"f{i}.py"}}
        for i in range(6)
    ]

    outcome = _drive_one_round(cmd, state, tool_calls)

    assert outcome == "continue"
    # Only the first 4 are kept
    assert len(tool_calls) == 4
    assert [tc["args"]["path"] for tc in tool_calls] == [
        "f0.py", "f1.py", "f2.py", "f3.py"
    ]
    # The 2 refused calls are recorded as ok=False
    refused_history = [h for h in state.tool_call_history if h[2] is False]
    assert len(refused_history) == 2
    assert all(h[0] == "filesystem_read" for h in refused_history)
    # The warned flag is set
    assert state._batch_cap_warned is True
    # A warning lands in the conversation
    last_user = [m for m in state.conversation if m["role"] == "user"][-1]
    assert "超限" in last_user["content"]
    assert "6" in last_user["content"]
    assert "4" in last_user["content"]


def test_batch_cap_keeps_full_batch_when_at_limit():
    """Exactly max_tools_per_batch calls → gate does nothing."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    tool_calls = [
        {"name": "filesystem_read", "args": {"path": f"f{i}.py"}}
        for i in range(4)
    ]

    outcome = _drive_one_round(cmd, state, tool_calls)

    assert outcome == "execute"
    assert len(tool_calls) == 4  # untouched
    assert getattr(state, "_batch_cap_warned", False) is False
    # No refused records
    assert all(h[2] is True for h in state.tool_call_history)


def test_batch_cap_silent_for_under_limit():
    """3 calls in a batch → gate does nothing."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    tool_calls = [
        {"name": "code_search", "args": {"q": i}} for i in range(3)
    ]

    outcome = _drive_one_round(cmd, state, tool_calls)

    assert outcome == "execute"
    assert len(tool_calls) == 3
    assert getattr(state, "_batch_cap_warned", False) is False


# ── One-shot behavior ──────────────────────────────────────────


def test_batch_cap_does_not_re_warn_on_subsequent_overflow():
    """After the first refusal, the warned flag is set.  The
    second oversized batch in the same turn is NOT re-warned —
    the model is expected to have learned.  Any continued
    over-use is then caught by the cumulative cap and the
    per-turn budget, not by this gate."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    state._batch_cap_warned = True
    state.conversation.append({"role": "user", "content": "previous nudge"})

    tool_calls = [{"name": "x", "args": {}} for _ in range(6)]
    conversation_warn_count_before = sum(
        1 for m in state.conversation
        if m["role"] == "user" and "超限" in m["content"]
    )

    outcome = _drive_one_round(cmd, state, tool_calls)

    # The gate does NOT fire this round
    assert outcome == "execute"
    # All 6 calls are passed through (the cumulative cap is the
    # one that will refuse them on the per-tool basis)
    assert len(tool_calls) == 6
    # No new warning was added
    conversation_warn_count_after = sum(
        1 for m in state.conversation
        if m["role"] == "user" and "超限" in m["content"]
    )
    assert conversation_warn_count_after == conversation_warn_count_before


# ── Refused calls feed the cumulative counter ─────────────────


def test_refused_overflow_calls_count_toward_cumulative_cap():
    """When the batch gate refuses 2 calls, those 2 must be
    recorded as ok=False.  Combined with the 4 kept calls (which
    the cross-phase cumulative cap will record as ok=True), the
    model cannot sidestep the cumulative cap by hiding the
    overflow in the refused batch."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    tool_calls = [
        {"name": "filesystem_read", "args": {"path": f"f{i}.py"}}
        for i in range(6)
    ]
    _drive_one_round(cmd, state, tool_calls)

    refused = [h for h in state.tool_call_history if h[2] is False]
    assert len(refused) == 2
    # The cumulative counter for filesystem_read now sees 2 ok=False
    # entries from the refused batch (the 4 kept calls are not yet
    # recorded — that happens in the main loop after the gate
    # allows execution).  This means a model that keeps retrying
    # the same huge batch will keep climbing the cumulative count
    # and trip the cross-phase cap.
    fs_refused_count = sum(1 for h in refused if h[0] == "filesystem_read")
    assert fs_refused_count == 2


# ── Cooperation with the cross-phase cap ──────────────────────


def test_batch_cap_runs_before_cumulative_cap():
    """In a 6-tool batch with cap=4, the first 4 are kept.  If
    those 4 are all the same tool, the cumulative cap will then
    fire on the NEXT batch (5th call of the same tool).  The
    batch cap does NOT duplicate that work — it just sizes the
    batch down so the model has to actually plan between
    rounds."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    # Model has 3 prior calls of filesystem_read (under the
    # cumulative cap of 4)
    for _ in range(3):
        state.record_tool_call("filesystem_read", {}, ok=True)

    # 6-call batch, all filesystem_read
    tool_calls = [
        {"name": "filesystem_read", "args": {"path": f"f{i}.py"}}
        for i in range(6)
    ]
    outcome = _drive_one_round(cmd, state, tool_calls)

    # Batch cap truncates to 4 — 2 refused
    assert outcome == "continue"
    assert len(tool_calls) == 4
    # The cumulative counter now sees 3 prior + 2 refused = 5
    # (the 4 kept calls are not yet recorded).  Once the
    # cross-phase cap reads tool_call_history, it will see 5
    # calls of filesystem_read and refuse any future call of
    # the same tool.
    fs_history = [h for h in state.tool_call_history if h[0] == "filesystem_read"]
    assert len(fs_history) == 5
    refused_count = sum(1 for h in fs_history if h[2] is False)
    assert refused_count == 2


# ── Refused tools are named in the warning ─────────────────────


def test_batch_cap_warning_names_refused_tools():
    """The warning message names which tool(s) were refused so
    the model knows what to drop or re-prioritise."""
    cmd = _make_cmd()
    state = RunState(phase=Phase.PLAN)
    # 4 filesystem_read kept, 2 code_search refused
    tool_calls = (
        [{"name": "filesystem_read", "args": {}} for _ in range(4)]
        + [{"name": "code_search", "args": {}} for _ in range(2)]
    )
    _drive_one_round(cmd, state, tool_calls)

    last_user = [m for m in state.conversation if m["role"] == "user"][-1]
    assert "code_search" in last_user["content"]
    assert "拒绝" in last_user["content"]
