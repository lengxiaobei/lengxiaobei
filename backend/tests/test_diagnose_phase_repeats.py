"""Tests for the DIAGNOSE-phase same-tool cap.

In the investigation phase, calling the same tool over and over is
the failure mode the user hit: ``list_files`` 6 times, no new
information, empty reply.  The cap is structural: when a tool has
already been called twice, the 3rd call is REFUSED at the loop
boundary, with a warning the model can act on.  This file pins
the ``RunState`` helper that the gate consults.
"""

from __future__ import annotations

from backend.core.agent_types import Phase, RunState


# ── Outside DIAGNOSE: never cap ────────────────────────────────


def test_no_cap_in_idle_phase():
    state = RunState(phase=Phase.IDLE)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)
    assert state.diagnose_phase_repeats() is None


def test_no_cap_in_plan_phase():
    state = RunState(phase=Phase.PLAN)
    for _ in range(5):
        state.record_tool_call("list_files", {}, ok=True)
    assert state.diagnose_phase_repeats() is None


def test_no_cap_in_execute_phase():
    state = RunState(phase=Phase.EXECUTE)
    for _ in range(5):
        state.record_tool_call("filesystem_edit", {}, ok=True)
    assert state.diagnose_phase_repeats() is None


def test_no_cap_in_verify_phase():
    state = RunState(phase=Phase.VERIFY)
    for _ in range(5):
        state.record_tool_call("code_search", {}, ok=True)
    assert state.diagnose_phase_repeats() is None


# ── Inside DIAGNOSE: cap at the configured threshold ──────────


def test_no_cap_below_threshold_in_diagnose():
    """One call — gate stays open.  The function returns the
    overused tool's name as soon as count >= max_calls - 1, which
    is 2 by default.  At count=1 the next call would still be
    only the 2nd, well under the cap of 3."""
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {}, ok=True)
    assert state.diagnose_phase_repeats() is None


def test_cap_fires_at_threshold_in_diagnose():
    """Two calls of list_files in DIAGNOSE → the next call would be
    the 3rd, which is forbidden → gate returns the tool name."""
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {"path": "."}, ok=True)
    state.record_tool_call("list_files", {"path": "."}, ok=True)
    assert state.diagnose_phase_repeats() == "list_files"


def test_cap_fires_only_for_the_overused_tool():
    """Different tools — only the one that hit the threshold is returned."""
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("code_search", {}, ok=True)
    # code_search only has 1 call → below threshold → not overused
    # list_files has 2 calls → at threshold → returned
    assert state.diagnose_phase_repeats() == "list_files"


def test_cap_uses_configurable_threshold():
    """max_calls=2 → threshold=1, so a single recorded call
    already means the next would be the 2nd (refused)."""
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {}, ok=True)
    # Already at threshold (1) — the next call would be the 2nd.
    assert state.diagnose_phase_repeats(max_calls=2) == "list_files"


def test_cap_records_refused_attempts_too():
    """A refused call (ok=False) is still recorded.  This is what
    makes the cap sticky: after the gate refuses once, the model
    can't keep emitting the same tool and hoping the gate won't
    notice on the next round."""
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)
    # Gate would refuse this 3rd call; we record it as ok=False
    # to keep the count climbing.
    state.record_tool_call("list_files", {}, ok=False)
    assert state.diagnose_phase_repeats() == "list_files"


def test_no_cap_when_history_is_empty():
    state = RunState(phase=Phase.DIAGNOSE)
    assert state.diagnose_phase_repeats() is None


# ── Interaction with check_stuck ──────────────────────────────
# ``check_stuck`` uses cumulative count >= 6 (Check 3) and
# recency >= 4 (Check 2).  The DIAGNOSE cap fires at 3, well
# before those — the cap is the FIRST line of defence, not a
# replacement for ``check_stuck``.


def test_diagnose_cap_fires_before_check_stuck():
    """The diagnose cap (threshold=3) fires at count=2 (the next
    call is the 3rd), and ``check_stuck``'s recency rule fires
    only at 4+ in the last 5.  The cap is the earlier signal."""
    state = RunState(phase=Phase.DIAGNOSE)
    state.record_tool_call("list_files", {}, ok=True)
    state.record_tool_call("list_files", {}, ok=True)
    # Cap fires (next would be 3rd), check_stuck does NOT
    assert state.diagnose_phase_repeats() == "list_files"
    assert state.check_stuck() is None
