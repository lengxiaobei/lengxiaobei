"""Shared types for the unified Commander execution loop."""

from __future__ import annotations

import enum
import json
import re
from dataclasses import dataclass, field
from typing import Any


# ── State Machine Phases ────────────────────────────────────────

class Phase(str, enum.Enum):
    """Agent execution phases. Flows: IDLE→DIAGNOSE→PLAN→EXECUTE→VERIFY→REFLECT"""
    IDLE = "idle"
    DIAGNOSE = "diagnose"
    PLAN = "plan"
    EXECUTE = "execute"
    VERIFY = "verify"
    REFLECT = "reflect"


PHASE_TRANSITIONS = {
    Phase.DIAGNOSE: Phase.PLAN,
    Phase.PLAN: Phase.EXECUTE,
    Phase.EXECUTE: Phase.VERIFY,
    Phase.VERIFY: Phase.REFLECT,
}

MAX_PHASE_FAILURES = 3


# ── Tool call format (model-agnostic) ───────────────────────────

TOOL_CALL_RE = re.compile(
    r'<tool\s+name=["\']([^"\']+)["\']>\s*(.*?)\s*</tool>',
    re.DOTALL,
)
XML_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*<tool_name>\s*(.*?)\s*</tool_name>\s*<args>\s*(.*?)\s*</args>\s*</tool_call>",
    re.DOTALL | re.IGNORECASE,
)
LEGACY_FUNCTION_TOOL_CALL_RE = re.compile(
    r"<tool_call>.*?</tool_call>",
    re.DOTALL | re.IGNORECASE,
)

TOOL_RESULT_TEMPLATE = (
    '<tool_result name="{name}">\n{result}\n</tool_result>'
)


# ── Data classes ────────────────────────────────────────────────

@dataclass
class ToolSpec:
    """Model-facing metadata for one runtime tool."""
    name: str
    description: str = ""
    category: str = "general"
    input_schema: dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnResult:
    """Result of a single agent loop run (may involve multiple tool calls)."""
    reply: str
    tool_calls: list[dict[str, Any]]
    recall_count: int
    goals_updated: bool
    elapsed_ms: float
    iterations: int = 0
    run_id: str = ""


@dataclass
class AgentConfig:
    """Configuration for the agent loop."""
    max_turns_per_session: int = 20
    # Cap on the agent's internal reasoning loop.  30 is the Hermes
    # autonomous-task ceiling; chat turns should use a tighter bound
    # (``max_tool_calls_per_turn``) so the model can't keep
    # investigating forever without producing a reply.
    max_tool_rounds: int = 30
    # Hard cap on cumulative tool calls per chat turn.  Once hit we
    # inject a "synthesize" nudge so the model produces text instead of
    # looping.  Tuned for a typical user turn (8-10 calls); autonomous
    # tasks bypass this and use ``max_tool_rounds``.
    max_tool_calls_per_turn: int = 12
    # After this many tool calls we start asking the model to wrap up.
    synthesize_nudge_threshold: int = 8
    # Per-tool cumulative cap, cross-phase.  Once a single tool has
    # been called this many times in one turn, the main loop
    # REFUSES further calls of it (warn once, then break with a
    # fallback summary).  Lower than ``max_tool_calls_per_turn``
    # because the failure mode is "one tool hammered, others fine".
    # See Commander's cross-phase gate.
    cumulative_tool_cap: int = 4
    # Per-batch cap — the max number of tool calls the model may
    # emit in a SINGLE response.  Without this, a model can dump
    # 10+ tool calls into one batch and run them all in parallel;
    # the cumulative cap only kicks in at the 5th call of any
    # one tool, by which time the burst has already started.
    # This cap is checked BEFORE the cross-phase cap, so the
    # model is forced to plan in smaller chunks.
    max_tools_per_batch: int = 4
    recall_limit: int = 12
    tool_timeout_seconds: float = 30.0
    memory_promotion_interval_seconds: float = 30 * 60
    goal_check_interval_seconds: float = 10 * 60
    prune_threshold: int = 5000
    max_phase_failures: int = MAX_PHASE_FAILURES


@dataclass
class RunState:
    """Tracks the state machine progress for a single agent run."""
    phase: Phase = Phase.IDLE
    round_num: int = 0
    failure_count: int = 0
    phase_failure_count: int = 0
    max_phase_failures: int = MAX_PHASE_FAILURES
    all_tool_calls: list = field(default_factory=list)
    tool_observations: list = field(default_factory=list)
    conversation: list = field(default_factory=list)
    final_reply: str = ""
    run_id: str = ""

    # Tool call guardrails (Hermes pattern)
    tool_call_history: list = field(default_factory=list)  # (name, args_hash, ok)
    stuck_warning_issued: bool = False

    def transition(self, to: Phase) -> None:
        self.phase = to

    def record_failure(self) -> None:
        self.failure_count += 1
        self.phase_failure_count += 1

    def record_tool_call(self, name: str, args: dict, ok: bool) -> None:
        """Record a tool call for guardrail tracking."""
        import hashlib
        args_str = json.dumps(args, sort_keys=True, default=str)
        args_hash = hashlib.md5(args_str.encode()).hexdigest()[:8]
        self.tool_call_history.append((name, args_hash, ok))

    def check_stuck(self) -> str | None:
        """Check if the model is stuck in a loop. Returns warning message or None.

        Two signal sources:
          1. Recency window (last 5 calls) — catches the "same tool 4x in
             a row" pattern that the user sees as a stuck agent.
          2. Full-history cumulative — catches "I called 8 list_files and
             5 shell_readonly across the turn" which the recency window
             misses once the model spreads calls out.
        """
        if len(self.tool_call_history) < 3:
            return None

        recent = self.tool_call_history[-5:]

        # Check 1: Same tool called 3+ times with same args and all failed
        exact_repeats = {}
        for name, args_hash, ok in recent:
            key = (name, args_hash)
            exact_repeats[key] = exact_repeats.get(key, 0) + (0 if ok else 1)
        for (name, _), fail_count in exact_repeats.items():
            if fail_count >= 3:
                return f"工具 {name} 已连续失败 {fail_count} 次，请换一种方法。"

        # Check 2: Same tool called 4+ times in the last 5 (recency)
        tool_counts: dict[str, int] = {}
        for name, _, _ in recent:
            tool_counts[name] = tool_counts.get(name, 0) + 1
        for name, count in tool_counts.items():
            if count >= 4:
                return f"工具 {name} 已被调用 {count} 次，请换一种方法或直接给出答案。"

        # Check 3: Cumulative count across the WHOLE turn — a tool
        # called 6+ times total is symptomatic even if spaced out.
        cumulative: dict[str, int] = {}
        for name, _, _ in self.tool_call_history:
            cumulative[name] = cumulative.get(name, 0) + 1
        for name, count in cumulative.items():
            if count >= 6:
                return (
                    f"工具 {name} 在本轮已累计调用 {count} 次（最近 5 次内 "
                    f"{tool_counts.get(name, 0)} 次）。请收尾给出答案，或换更高效的方法。"
                )

        return None

    def diagnose_phase_repeats(self, max_calls: int = 3) -> str | None:
        """In DIAGNOSE phase, return the name of any tool that is at
        risk of being called too many times.

        With ``max_calls=3`` (the default), the function returns a
        tool name as soon as 2 calls have already been recorded —
        i.e. the next call would be the 3rd, which the gate refuses.
        Outside DIAGNOSE this method always returns ``None``: this
        rule only applies to the investigation phase, where the
        failure mode is "re-read the same file / re-run the same
        search, get nothing new".
        """
        if self.phase != Phase.DIAGNOSE:
            return None
        threshold = max_calls - 1
        counts: dict[str, int] = {}
        for name, _, _ in self.tool_call_history:
            counts[name] = counts.get(name, 0) + 1
        for name, count in counts.items():
            if count >= threshold:
                return name
        return None

    def cross_phase_cumulative_overuse(
        self, max_calls: int = 4
    ) -> dict[str, int] | None:
        """Return a mapping of tool name → cumulative call count for
        any tool that has already exceeded ``max_calls`` calls
        this turn, regardless of phase.  Returns ``None`` if no
        tool is over the limit.

        Unlike :meth:`diagnose_phase_repeats`, this rule applies
        in every phase.  It catches the "the model spread its
        repeats across phases, so the recency window missed it"
        pattern — e.g. f5e60286-style 15 tools in 23s where
        ``filesystem_read`` was called 5 times across PLAN and
        EXECUTE with different paths.

        The default ``max_calls=4`` is intentionally below
        :meth:`check_stuck`'s cumulative threshold of 6, and the
        caller treats this as a hard refuse (not a warning) so
        the model cannot ignore it.  See Commander's main loop
        gate.
        """
        counts: dict[str, int] = {}
        for name, _, _ in self.tool_call_history:
            counts[name] = counts.get(name, 0) + 1
        over = {n: c for n, c in counts.items() if c >= max_calls}
        return over or None

    @property
    def should_force_reflect(self) -> bool:
        return self.phase_failure_count >= self.max_phase_failures
