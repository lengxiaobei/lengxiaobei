"""Shared types for the unified agent loop.

Extracted from AgentLoop to avoid circular imports between Commander and AgentLoop.
"""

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
    max_tool_rounds: int = 30  # Increased from 10 to match Hermes (50-90)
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
        """Check if the model is stuck in a loop. Returns warning message or None."""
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

        # Check 2: Same tool called 4+ times (regardless of args)
        tool_counts = {}
        for name, _, _ in recent:
            tool_counts[name] = tool_counts.get(name, 0) + 1
        for name, count in tool_counts.items():
            if count >= 4:
                return f"工具 {name} 已被调用 {count} 次，请换一种方法或直接给出答案。"

        return None

    @property
    def should_force_reflect(self) -> bool:
        return self.phase_failure_count >= self.max_phase_failures
