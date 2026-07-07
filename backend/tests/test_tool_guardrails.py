"""Tests for the pure tool-call guardrail controller.

This module is the migration target for the chat-path gates that
currently live inline in ``commander.py``.  Tests pin both the
default behaviour (which must remain compatible with the existing
hardcoded gates) and the new features (idempotent vs mutating
split, synthetic results for blocked calls, halt action that ends
the turn).

The controller is pure — no agent state, no LLM calls.  Each test
constructs a fresh controller, drives it with ``before_call`` /
``after_call``, and asserts on the returned decisions.
"""

from __future__ import annotations

import json

from backend.core.tool_guardrails import (
    DEFAULT_IDEMPOTENT_TOOLS,
    DEFAULT_MUTATING_TOOLS,
    ToolCallGuardrailConfig,
    ToolCallGuardrailController,
    ToolCallSignature,
    ToolGuardrailDecision,
    append_toolguard_guidance,
    canonical_tool_args,
    classify_tool_failure,
    toolguard_synthetic_result,
)


# ── Config defaults ───────────────────────────────────────────────────


def test_config_defaults_match_existing_commander_behaviour():
    """The defaults must equal the values that are currently hardcoded
    in ``commander.py`` and ``agent_types.py``.  A future refactor
    that swaps the controller in at the gate points will be
    behaviour-preserving only if these match.
    """
    cfg = ToolCallGuardrailConfig()
    assert cfg.max_tools_per_batch == 4
    assert cfg.cumulative_tool_cap == 4
    assert cfg.max_tool_calls_per_turn == 12
    assert cfg.synthesize_nudge_threshold == 8
    assert cfg.exact_failure_warn_after == 3
    assert cfg.exact_failure_block_after == 5
    assert cfg.same_tool_failure_warn_after == 4
    assert cfg.same_tool_failure_halt_after == 6
    assert cfg.no_progress_warn_after == 3
    assert cfg.no_progress_block_after == 5
    # Default feature toggles
    assert cfg.hard_stop_enabled is True
    assert cfg.warnings_enabled is True
    # Default tool classification
    assert "filesystem_read" in cfg.idempotent_tools
    assert "filesystem_write" in cfg.mutating_tools
    assert cfg.mutating_threshold_multiplier == 0.5


def test_config_is_frozen():
    """Frozen dataclass — runtime must not mutate the config
    between turns.  Tests use the ``replace`` pattern instead."""
    import dataclasses

    cfg = ToolCallGuardrailConfig()
    with __import__("pytest").raises(dataclasses.FrozenInstanceError):
        cfg.max_tools_per_batch = 10  # type: ignore[misc]


def test_config_from_mapping_with_none_returns_defaults():
    cfg = ToolCallGuardrailConfig.from_mapping(None)
    assert cfg == ToolCallGuardrailConfig()


def test_config_from_mapping_overrides_thresholds():
    cfg = ToolCallGuardrailConfig.from_mapping(
        {
            "max_tools_per_batch": 8,
            "cumulative_tool_cap": 6,
            "max_tool_calls_per_turn": 20,
            "hard_stop_enabled": False,
        }
    )
    assert cfg.max_tools_per_batch == 8
    assert cfg.cumulative_tool_cap == 6
    assert cfg.max_tool_calls_per_turn == 20
    assert cfg.hard_stop_enabled is False
    # Untouched fields keep their defaults
    assert cfg.synthesize_nudge_threshold == 8


def test_config_from_mapping_handles_string_bool():
    """Some config sources (yaml, env) pass booleans as strings."""
    cfg = ToolCallGuardrailConfig.from_mapping(
        {"hard_stop_enabled": "false", "warnings_enabled": "off"}
    )
    assert cfg.hard_stop_enabled is False
    assert cfg.warnings_enabled is False

    cfg2 = ToolCallGuardrailConfig.from_mapping(
        {"hard_stop_enabled": "true", "warnings_enabled": "on"}
    )
    assert cfg2.hard_stop_enabled is True
    assert cfg2.warnings_enabled is True


def test_config_from_mapping_handles_csv_frozenset():
    cfg = ToolCallGuardrailConfig.from_mapping(
        {"idempotent_tools": "a, b, c", "mutating_tools": ["x", "y"]}
    )
    assert cfg.idempotent_tools == frozenset({"a", "b", "c"})
    assert cfg.mutating_tools == frozenset({"x", "y"})


def test_config_from_mapping_ignores_malformed_values():
    """Bad values fall back to defaults silently — config parsing
    should never crash the agent boot path."""
    cfg = ToolCallGuardrailConfig.from_mapping(
        {
            "max_tools_per_batch": "not a number",
            "cumulative_tool_cap": -1,  # below min
            "hard_stop_enabled": "maybe",  # unrecognised bool string
        }
    )
    assert cfg.max_tools_per_batch == 4  # default
    assert cfg.cumulative_tool_cap == 4  # default
    assert cfg.hard_stop_enabled is True  # default


def test_effective_cumulative_cap_uses_mutating_multiplier():
    """Mutating tools get the multiplier applied; idempotent tools
    don't.  Unknown tools default to the mutating cap (the
    conservative default — unknown != safe)."""
    cfg = ToolCallGuardrailConfig()
    assert cfg.effective_cumulative_cap("filesystem_read") == 4
    assert cfg.effective_cumulative_cap("filesystem_write") == 2
    assert cfg.effective_cumulative_cap("unknown_tool_xyz") == 2

    # Disable the split
    import dataclasses

    cfg2 = dataclasses.replace(cfg, mutating_threshold_multiplier=1.0)
    assert cfg2.effective_cumulative_cap("filesystem_write") == 4


# ── Signature ─────────────────────────────────────────────────────────


def test_signature_is_stable_for_equal_args_regardless_of_key_order():
    """Same logical args, different key order → same hash."""
    a = ToolCallSignature.from_call("foo", {"x": 1, "y": 2})
    b = ToolCallSignature.from_call("foo", {"y": 2, "x": 1})
    assert a == b
    assert a.args_hash == b.args_hash


def test_signature_differs_for_different_args():
    a = ToolCallSignature.from_call("foo", {"x": 1})
    b = ToolCallSignature.from_call("foo", {"x": 2})
    assert a != b


def test_signature_differs_for_different_tool_names():
    a = ToolCallSignature.from_call("foo", {"x": 1})
    b = ToolCallSignature.from_call("bar", {"x": 1})
    assert a != b


def test_signature_handles_none_args():
    """``None`` is coerced to {} — same empty-args call produces
    the same signature regardless of whether the caller passed
    None or an empty dict."""
    a = ToolCallSignature.from_call("foo", None)
    b = ToolCallSignature.from_call("foo", {})
    assert a == b


def test_signature_to_metadata_strips_args_values():
    """Metadata is meant for tracing — must NOT leak raw argument
    values (paths, queries, PII).  Only the hash is exposed."""
    sig = ToolCallSignature.from_call("read", {"path": "/secret/file.txt"})
    meta = sig.to_metadata()
    assert meta == {"tool_name": "read", "args_hash": sig.args_hash}
    assert "secret" not in meta["args_hash"]
    # The hash is non-reversible; assert it's not just a path echo
    assert len(meta["args_hash"]) == 64  # sha256 hex


# ── canonical_tool_args ───────────────────────────────────────────────


def test_canonical_args_sorts_keys():
    a = canonical_tool_args({"b": 2, "a": 1})
    b = canonical_tool_args({"a": 1, "b": 2})
    assert a == b
    assert a == '{"a":1,"b":2}'


def test_canonical_args_compact_separators():
    """No spaces in output — keeps the dedup key small."""
    assert canonical_tool_args({"x": 1}) == '{"x":1}'


def test_canonical_args_unicode_safe():
    """Chinese characters in tool args must be preserved (not
    escaped) for readability of the dedup key during debugging."""
    out = canonical_tool_args({"path": "桌面"})
    assert "桌面" in out


def test_canonical_args_raises_on_non_mapping():
    """Defensive — caller's _coerce_args should prevent this, but
    raise rather than silently producing a useless key."""
    import pytest

    with pytest.raises(TypeError):
        canonical_tool_args("not a mapping")  # type: ignore[arg-type]


# ── classify_tool_failure ─────────────────────────────────────────────


def test_classify_detects_error_in_json_string():
    failed, hint = classify_tool_failure("foo", '{"error": "file not found"}')
    assert failed is True
    assert "error" in hint.lower()


def test_classify_detects_failed_in_json_string():
    failed, _ = classify_tool_failure("foo", '{"failed": true}')
    assert failed is True


def test_classify_detects_dict_with_ok_false():
    failed, _ = classify_tool_failure("foo", {"ok": False, "error": "boom"})
    assert failed is True


def test_classify_passes_through_clean_dict():
    failed, hint = classify_tool_failure("foo", {"ok": True, "data": [1, 2, 3]})
    assert failed is False
    assert hint == ""


def test_classify_passes_through_clean_string():
    failed, _ = classify_tool_failure("foo", "all good, no error here")
    assert failed is False


def test_classify_handles_none():
    failed, hint = classify_tool_failure("foo", None)
    assert failed is False
    assert hint == ""


def test_classify_detects_leading_error_keyword():
    failed, _ = classify_tool_failure("foo", "Error: connection refused")
    assert failed is True


# ── Synthetic result + guidance helpers ───────────────────────────────


def test_synthetic_result_for_blocked_call():
    d = ToolGuardrailDecision(
        action="block", code="cumulative_cap",
        message="over the limit", tool_name="foo", count=5,
    )
    out = json.loads(toolguard_synthetic_result(d))
    assert "error" in out
    assert "guardrail" in out
    assert out["guardrail"]["action"] == "block"
    assert out["guardrail"]["tool_name"] == "foo"
    assert out["guardrail"]["count"] == 5


def test_synthetic_result_falls_back_to_code_when_no_message():
    d = ToolGuardrailDecision(action="block", code="silent_block")
    out = json.loads(toolguard_synthetic_result(d))
    assert "silent_block" in out["error"]


def test_append_guidance_for_warn():
    d = ToolGuardrailDecision(
        action="warn", code="loop_warn", message="watch it", tool_name="x", count=3,
    )
    out = append_toolguard_guidance("plain result", d)
    assert "plain result" in out
    assert "loop_warn" in out
    assert "Tool loop warning" in out
    assert "watch it" in out


def test_append_guidance_for_halt_uses_distinct_label():
    d = ToolGuardrailDecision(
        action="halt", code="halt_reason", message="stop now", tool_name="x",
    )
    out = append_toolguard_guidance("plain", d)
    assert "Tool loop hard stop" in out
    assert "stop now" in out


def test_append_guidance_no_op_for_allow():
    d = ToolGuardrailDecision(action="allow", tool_name="x")
    assert append_toolguard_guidance("result", d) == "result"


def test_append_guidance_no_op_when_message_empty():
    """Edge case: warn/halt decision with no message should NOT
    append anything (avoids a useless "[Tool loop warning: ]" suffix)."""
    d = ToolGuardrailDecision(action="warn", tool_name="x", message="")
    assert append_toolguard_guidance("result", d) == "result"


def test_append_guidance_handles_non_string_result():
    d = ToolGuardrailDecision(action="warn", code="c", message="m")
    out = append_toolguard_guidance({"ok": True}, d)
    assert "ok" in out  # dict got serialised


# ── before_call: cross-phase cumulative cap ───────────────────────────


def test_before_call_first_time_allows():
    c = ToolCallGuardrailController()
    d = c.before_call("filesystem_read", {"path": "x.py"})
    assert d.action == "allow"
    assert d.tool_name == "filesystem_read"
    assert d.signature is not None


def test_before_call_halts_when_idempotent_cap_reached():
    """Default cap=4 for idempotent tools.  The 5th call (after 4
    prior observations) is halted by before_call."""
    c = ToolCallGuardrailController()
    for i in range(4):
        c.after_call("filesystem_read", {"path": f"f{i}.py"}, "ok")
    d = c.before_call("filesystem_read", {"path": "f5.py"})
    assert d.action == "halt"
    assert d.code == "cumulative_cap"
    assert d.count == 4
    assert c.halt_decision is d


def test_before_call_halts_when_mutating_cap_reached():
    """Mutating cap=4*0.5=2.  After 2 prior calls, the 3rd is halted."""
    c = ToolCallGuardrailController()
    c.after_call("filesystem_write", {"path": "a.py"}, "ok")
    c.after_call("filesystem_write", {"path": "b.py"}, "ok")
    d = c.before_call("filesystem_write", {"path": "c.py"})
    assert d.action == "halt"
    assert d.code == "cumulative_cap"
    assert d.count == 2


def test_before_call_uses_args_for_dedup_only_via_signature():
    """Cumulative cap is by tool name (any args), not by signature.
    A model calling filesystem_read 4 times with 4 different paths
    is still halted on the 5th call."""
    c = ToolCallGuardrailController()
    for i in range(4):
        c.after_call("filesystem_read", {"path": f"f{i}.py"}, "ok")
    d = c.before_call("filesystem_read", {"path": "totally_different.py"})
    assert d.action == "halt"
    assert d.count == 4


def test_before_call_with_hard_stop_disabled_returns_block_not_halt():
    """In autonomous / planning mode, hard_stop_enabled=False means
    we still refuse, but the runtime can decide whether to halt the
    turn.  This is the hermes-style separation of concerns."""
    cfg = ToolCallGuardrailConfig(
        cumulative_tool_cap=2, hard_stop_enabled=False
    )
    c = ToolCallGuardrailController(cfg)
    c.after_call("filesystem_read", {"path": "a"}, "ok")
    c.after_call("filesystem_read", {"path": "b"}, "ok")
    d = c.before_call("filesystem_read", {"path": "c"})
    assert d.action == "block"  # not "halt"
    assert d.code == "cumulative_cap"
    # halt_decision is NOT set in block-only mode — the runtime
    # decides whether to actually stop the turn.
    assert c.halt_decision is None


# ── after_call: exact-failure detector ────────────────────────────────


def test_after_call_records_failure_when_failed_true():
    c = ToolCallGuardrailController()
    d = c.after_call("foo", {"x": 1}, "result", failed=True)
    # Below the warn threshold (3) — silent allow.
    assert d.action == "allow"
    assert d.count == 1


def test_after_call_warns_after_n_exact_failures():
    c = ToolCallGuardrailController()
    c.after_call("foo", {"x": 1}, "x", failed=True)
    c.after_call("foo", {"x": 1}, "x", failed=True)
    d = c.after_call("foo", {"x": 1}, "x", failed=True)
    # 3rd consecutive failure → warn (default warn_after=3)
    assert d.action == "warn"
    assert d.code == "exact_failure_warn"
    assert d.count == 3


def test_after_call_blocks_after_block_threshold():
    """exact_failure_block_after=5.  With the cumulative cap
    raised so it doesn't fire first, the 5th consecutive failure
    of the same call should be blocked at the NEXT before_call.
    """
    cfg = ToolCallGuardrailConfig(
        cumulative_tool_cap=20,  # raise so cumulative doesn't fire
        exact_failure_block_after=5,
    )
    c = ToolCallGuardrailController(cfg)
    for _ in range(5):
        c.after_call("foo", {"x": 1}, "x", failed=True)
    # The 5th after_call itself is just a "warn" — the block
    # fires on the NEXT before_call against the same signature.
    d = c.before_call("foo", {"x": 1})
    assert d.action == "block"
    assert d.code == "exact_failure_block"
    assert d.count == 5


def test_after_call_does_not_count_different_args_as_same_failure():
    """Same tool, different args → not an exact-failure loop."""
    c = ToolCallGuardrailController()
    for i in range(5):
        c.after_call("foo", {"x": i}, "x", failed=True)
    # 5 failures but with different args — exact-failure detector
    # is silent.  before_call returns allow (cumulative cap is
    # 4 and we've only made 4 after_calls — need 4 prior for halt).
    d = c.before_call("foo", {"x": 99})
    # Actually 5 calls so cumulative kicks in first
    assert d.action == "halt"  # cumulative cap fires


def test_after_call_clears_exact_failure_on_success():
    c = ToolCallGuardrailController()
    c.after_call("foo", {"x": 1}, "x", failed=True)
    c.after_call("foo", {"x": 1}, "x", failed=True)
    c.after_call("foo", {"x": 1}, "ok")  # success — clears the count
    # Next failure should be treated as fresh.
    d = c.after_call("foo", {"x": 1}, "x", failed=True)
    assert d.action == "allow"
    assert d.count == 1


# ── after_call: same-tool-failure detector ────────────────────────────


def test_after_call_warns_after_n_failures_of_same_tool():
    c = ToolCallGuardrailController()
    c.after_call("foo", {"x": 1}, "x", failed=True)
    c.after_call("foo", {"x": 2}, "x", failed=True)
    c.after_call("foo", {"x": 3}, "x", failed=True)
    d = c.after_call("foo", {"x": 4}, "x", failed=True)
    # 4th failure of the same tool → warn (default warn_after=4)
    assert d.action == "warn"
    assert d.code == "same_tool_failure_warn"
    assert d.count == 4


def test_after_call_halts_after_n_failures_of_same_tool():
    c = ToolCallGuardrailController()
    for i in range(6):
        d = c.after_call("foo", {"x": i}, "x", failed=True)
    # The 6th failure hits the halt threshold.
    assert d.action == "halt"
    assert d.code == "same_tool_failure_halt"
    assert d.count == 6
    assert c.halt_decision is d


def test_after_call_clears_same_tool_failure_on_success():
    c = ToolCallGuardrailController()
    c.after_call("foo", {"x": 1}, "x", failed=True)
    c.after_call("foo", {"x": 2}, "x", failed=True)
    c.after_call("foo", {"x": 3}, "ok")  # success clears
    # 4 fresh failures — should hit warn at 4, not early.
    for i in range(3):
        c.after_call("foo", {"x": 100 + i}, "x", failed=True)
    d = c.after_call("foo", {"x": 200}, "x", failed=True)
    assert d.action == "warn"
    assert d.count == 4


# ── after_call: no-progress detector (idempotent only) ───────────────


def test_no_progress_warns_for_idempotent_repeat():
    c = ToolCallGuardrailController()
    c.after_call("filesystem_read", {"path": "x.py"}, "same content")
    c.after_call("filesystem_read", {"path": "x.py"}, "same content")
    d = c.after_call("filesystem_read", {"path": "x.py"}, "same content")
    # 3rd identical result → warn (default warn_after=3)
    assert d.action == "warn"
    assert d.code == "no_progress_warn"
    assert d.count == 3


def test_no_progress_does_not_trigger_for_mutating_tool():
    """Mutating tools don't have the no_progress detector — the
    whole point is that mutating calls are supposed to do
    something.  Even if the model re-runs the same mutating call
    5 times, only the same-tool-failure / cumulative gates fire."""
    c = ToolCallGuardrailController()
    for _ in range(5):
        d = c.after_call(
            "filesystem_write", {"path": "a"}, "ok",
        )
    # No no_progress_warn — these were successes.
    assert d.action == "allow"


def test_no_progress_clears_on_different_result():
    c = ToolCallGuardrailController()
    c.after_call("filesystem_read", {"p": "x"}, "result A")
    c.after_call("filesystem_read", {"p": "x"}, "result A")
    # Different result resets the counter
    c.after_call("filesystem_read", {"p": "x"}, "result B")
    # Two more A's — should NOT warn (counter is fresh after B).
    c.after_call("filesystem_read", {"p": "x"}, "result A")
    d = c.after_call("filesystem_read", {"p": "x"}, "result A")
    assert d.action == "allow"  # counter only at 2


def test_no_progress_handles_dict_results():
    """If the tool returns a dict, the no_progress detector hashes
    the canonical JSON, not the repr.  Same dict with different
    key orders should be treated as the same result."""
    # Use an idempotent tool name so the no_progress detector fires.
    c = ToolCallGuardrailController()
    c.after_call("filesystem_read", {"x": 1}, {"a": 1, "b": 2})
    c.after_call("filesystem_read", {"x": 1}, {"b": 2, "a": 1})  # reordered
    d = c.after_call("filesystem_read", {"x": 1}, {"a": 1, "b": 2})
    # 3rd identical-result call → warn
    assert d.action == "warn"
    assert d.count == 3


# ── Feature toggles ──────────────────────────────────────────────────


def test_hard_stop_disabled_prevents_blocks_and_halts():
    """With hard_stop_enabled=False, the controller returns block
    (refuse this call) but never halt (don't auto-end the turn).
    The runtime gets to decide whether to break the loop.  Useful
    for autonomous tasks where the model needs a real budget."""
    cfg = ToolCallGuardrailConfig(
        cumulative_tool_cap=2,
        same_tool_failure_halt_after=2,
        exact_failure_block_after=2,
        hard_stop_enabled=False,
    )
    c = ToolCallGuardrailController(cfg)
    # Push the cumulative cap over the limit
    c.after_call("foo", {}, "ok")
    c.after_call("foo", {}, "ok")
    d = c.before_call("foo", {})
    # With hard_stop_enabled=False, action is "block" (not "halt")
    # and halt_decision is NOT set — runtime decides.
    assert d.action == "block"
    assert c.halt_decision is None

    # Now check the failure detectors — they should never halt either
    c2 = ToolCallGuardrailController(cfg)
    for _ in range(3):
        c2.after_call("foo", {"x": 1}, "x", failed=True)
    # 3rd failure of same tool — would be warn (not halt) when
    # hard_stop_enabled=False, because the same_tool_failure_halt
    # gate is gated on hard_stop_enabled too.
    d2 = c2.after_call("foo", {"x": 2}, "x", failed=True)
    assert d2.action in {"allow", "warn"}
    assert c2.halt_decision is None


def test_warnings_disabled_silences_warn_action():
    """warnings_enabled=False → controller never returns 'warn' for
    any detector.  State is still recorded (the test below shows
    counters still tick), but no message is emitted."""
    cfg = ToolCallGuardrailConfig(
        exact_failure_warn_after=2,
        no_progress_warn_after=2,
        warnings_enabled=False,
    )
    c = ToolCallGuardrailController(cfg)
    c.after_call("foo", {"x": 1}, "x", failed=True)
    d = c.after_call("foo", {"x": 1}, "x", failed=True)
    # count still incremented, but action is not 'warn'
    assert d.count == 2
    assert d.action == "allow"


# ── reset_for_turn ────────────────────────────────────────────────────


def test_reset_clears_all_state():
    c = ToolCallGuardrailController()
    # Push 6 failures to trigger halt (default halt_after=6)
    for i in range(6):
        c.after_call("foo", {"x": i}, "x", failed=True)
    assert c.halt_decision is not None
    c.reset_for_turn()
    # Halt cleared
    assert c.halt_decision is None
    # Counters cleared — next before_call is allow
    d = c.before_call("foo", {"x": 1})
    assert d.action == "allow"
    # And the next failure is fresh (not 6th in a row)
    d2 = c.after_call("foo", {"x": 1}, "x", failed=True)
    assert d2.action == "allow"
    assert d2.count == 1


def test_reset_is_idempotent():
    c = ToolCallGuardrailController()
    c.reset_for_turn()
    c.reset_for_turn()  # should not raise


# ── Tool classification ──────────────────────────────────────────────


def test_default_idempotent_includes_common_read_tools():
    """The defaults should cover the read-side tools the chat path
    commonly uses.  Pin this so a future tool addition doesn't
    silently demote a read tool to 'unknown'."""
    for name in (
        "filesystem_list", "filesystem_read", "code_search",
        "shell_readonly", "web_fetch", "memory_search",
    ):
        assert name in DEFAULT_IDEMPOTENT_TOOLS, name


def test_default_mutating_includes_common_write_tools():
    for name in (
        "shell_exec", "filesystem_write", "filesystem_edit",
        "filesystem_delete",
    ):
        assert name in DEFAULT_MUTATING_TOOLS, name


def test_idempotent_and_mutating_are_disjoint():
    """A tool cannot be in both sets — if it is, the mutating
    classification wins (lower threshold = more conservative)."""
    overlap = DEFAULT_IDEMPOTENT_TOOLS & DEFAULT_MUTATING_TOOLS
    assert not overlap, f"tools in both sets: {overlap}"


def test_unknown_tool_treated_as_mutating():
    """Unknown tool (not in either set) defaults to NOT
    idempotent — the conservative default.  Documented
    behaviour — see ``_is_idempotent``."""
    c = ToolCallGuardrailController()
    assert c._is_idempotent("totally_unknown_tool") is False


def test_mutating_tool_explicitly_not_idempotent():
    c = ToolCallGuardrailController()
    assert c._is_idempotent("filesystem_write") is False


# ── Cooperation between detectors ─────────────────────────────────────


def test_three_detectors_fire_in_distinct_paths():
    """The three detectors are independent:

    * exact_failure_warn — same tool + same args + N failures
    * same_tool_failure_warn — same tool + N failures, any args
    * no_progress_warn — same tool + same args + same result, success

    Each has its own counter and threshold.  This test confirms
    they don't interfere with each other."""
    c = ToolCallGuardrailController()

    # exact_failure: 3 calls of (foo, {x:1}) all fail
    for _ in range(2):
        c.after_call("foo", {"x": 1}, "x", failed=True)
    d_exact = c.after_call("foo", {"x": 1}, "x", failed=True)
    assert d_exact.code == "exact_failure_warn"

    # same_tool_failure: 4 different-args failures (resets to 0 first)
    c2 = ToolCallGuardrailController()
    for i in range(3):
        c2.after_call("foo", {"x": i}, "x", failed=True)
    d_same = c2.after_call("foo", {"x": 99}, "x", failed=True)
    assert d_same.code == "same_tool_failure_warn"

    # no_progress: 3 successful calls with same result
    c3 = ToolCallGuardrailController()
    for _ in range(2):
        c3.after_call("filesystem_read", {"p": "x"}, "same")
    d_no_prog = c3.after_call("filesystem_read", {"p": "x"}, "same")
    assert d_no_prog.code == "no_progress_warn"


def test_cumulative_cap_fires_before_detectors():
    """If the cumulative cap is hit, the controller halts on
    before_call BEFORE any per-call detector would fire on
    after_call.  This is the right ordering — the cap is a
    hard limit, not a soft warning."""
    c = ToolCallGuardrailController()
    # Push past the cap (idempotent=4)
    for i in range(4):
        c.after_call("foo", {"x": i}, "ok")
    # 5th call: before_call halts before the tool is even invoked
    d = c.before_call("foo", {"x": 99})
    assert d.action == "halt"
    # The runtime should NOT have called after_call for this
    # refused call — total count stays at 4, not 5.


def test_block_decision_locks_halt_decision():
    """Once a block/halt decision is set, subsequent before_calls
    don't overwrite it.  The runtime reads halt_decision between
    rounds and uses the FIRST halt to break."""
    c = ToolCallGuardrailController()
    cfg = ToolCallGuardrailConfig(cumulative_tool_cap=2)
    c = ToolCallGuardrailController(cfg)
    c.after_call("foo", {}, "ok")
    c.after_call("foo", {}, "ok")
    d1 = c.before_call("foo", {})
    assert d1.action == "halt"
    # Subsequent before_call: still a halt, but halt_decision is
    # the FIRST one (locked).
    d2 = c.before_call("foo", {})
    assert d2.action == "halt"
    assert c.halt_decision is d1  # not d2


# ── Realistic scenario ────────────────────────────────────────────────


def test_scenario_15_tool_f5e60286_failure_mode():
    """Replays the f5e60286 case from the bug report: 15 tools in
    23 seconds, with the model hammering filesystem_read and
    shell_readonly across phases.  The controller should
    intercept the burst before the model gets to call 15."""
    c = ToolCallGuardrailController()
    actions_seen: list[str] = []

    # Model's actual call pattern: read, read, read, read, read, read...
    for i in range(10):
        c.after_call(
            "filesystem_read", {"path": f"f{i}.py"}, "content",
        )
        d = c.before_call(
            "filesystem_read", {"path": f"f{i+1}.py"},
        )
        actions_seen.append(d.action)
        if d.should_halt:
            break

    # The burst should have been halted at or before call 5 (the
    # cap=4 means call 5 is the 5th prior + 1 = halted).
    halt_index = next(
        i for i, a in enumerate(actions_seen) if a == "halt"
    )
    assert halt_index <= 4, (
        f"halt didn't fire early enough: {actions_seen}"
    )
    # No 'allow' actions should appear after the first halt
    assert "allow" not in actions_seen[halt_index + 1:]


def test_scenario_vague_action_request_does_not_trigger_halt():
    """Counterpart: a normal "read 1-2 files" interaction never
    hits the cap.  The controller should not halt (warnings about
    repeated results are OK; halts are the failure mode we
    guard against)."""
    c = ToolCallGuardrailController()
    decisions = []
    for i in range(3):
        d_before = c.before_call(
            "filesystem_list", {"path": "."},
        )
        c.after_call(
            "filesystem_list", {"path": "."}, ["a.py", "b.py"],
        )
        # Use a different result per iteration so the no_progress
        # detector doesn't fire — we want to verify the cap path
        # is silent, not the no_progress path.
        d_after = c.after_call(
            "filesystem_read", {"path": f"file{i}.py"}, f"content {i}",
        )
        decisions.append((d_before.action, d_after.action))
    # None of them should be "halt" — the failure mode we're
    # guarding against.  Warn / allow are both fine.
    for before_action, after_action in decisions:
        assert before_action != "halt", decisions
        assert after_action != "halt", decisions
