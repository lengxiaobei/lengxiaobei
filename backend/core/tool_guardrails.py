"""Pure tool-call loop guardrail primitives.

This module is intentionally side-effect free.  The controller
tracks per-turn tool-call observations and returns decisions; the
runtime (Commander's main loop) decides whether those decisions
become warning guidance injected into the conversation, synthetic
tool results that feed back to the model, or controlled turn halts.

Modelled after hermes-agent's ``agent/tool_guardrails.py`` with two
key differences:

* We keep the existing lengxiaobei threshold defaults so a swap-in
  refactor is behaviour-preserving.  Tuning is then a yaml / env
  change, not a code change.
* We keep an explicit ``max_tools_per_batch`` and
  ``max_tool_calls_per_turn`` knob (the "I dumped 10 calls into one
  response" and the "I burned 20 calls across the turn" failure
  modes), which hermes' iteration budget doesn't model separately.

No imports of ``commander``, ``agent_types``, or any state object.
The controller is constructed per turn and reset on each new turn.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


# ── Default tool classifications ──────────────────────────────────────
#
# Idempotent: read-only, returning the same result for the same args is
# harmless.  Higher call thresholds are fine (the model can re-read a
# file after a context edit).
#
# Mutating: writes to disk, runs shell, edits state.  Lower thresholds
# because a model that hammers a mutating tool is more likely to do
# damage than just waste a budget.
#
# Tools not in either set are treated as "unknown" — they get the
# mutating (conservative) threshold.  This is the right default:
# unknown ≠ safe, and the cost of a false positive (blocking a
# legitimate call) is much lower than the cost of a false negative
# (letting a model spam ``write_file``).

DEFAULT_IDEMPOTENT_TOOLS: frozenset[str] = frozenset(
    {
        "filesystem_list",
        "filesystem_read",
        "filesystem_search",
        "code_search",
        "shell_readonly",
        "web_fetch",
        "web_search",
        "memory_search",
        "memory_recall",
        "list_files",
        "read_file",
        "search_files",
        "session_search",
    }
)

DEFAULT_MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "shell_exec",
        "filesystem_write",
        "filesystem_edit",
        "filesystem_delete",
        "filesystem_append",
        "write_file",
        "patch",
        "edit",
        "delete",
        "memory_save",
        "todo",
    }
)


# ── Configuration ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class ToolCallGuardrailConfig:
    """Thresholds for per-turn tool-call loop detection.

    Defaults are tuned to match the existing hardcoded behaviour in
    ``commander.py`` (see the per-batch cap, cross-phase cumulative
    cap, and synthesize-nudge logic).  Production callers in the
    chat path can override individual fields via the
    ``from_mapping`` classmethod or by constructing a new config
    with the desired values.
    """

    # ── Per-batch cap ──────────────────────────────────────────────
    # Maximum tool calls the model may emit in a SINGLE response.
    # The main loop splits the batch — the first N are kept, the
    # rest are refused with a strong warning.  4 matches the
    # existing commander.py default.
    max_tools_per_batch: int = 4

    # ── Per-tool cumulative cap (cross-phase) ──────────────────────
    # Once a single tool has been called this many times in a turn
    # (regardless of phase), the main loop REFUSES further calls of
    # it.  Below the cap, calls are allowed; above, refused.  4
    # matches the existing ``cumulative_tool_cap`` default.
    cumulative_tool_cap: int = 4

    # ── Per-turn tool budget ───────────────────────────────────────
    # Hard cap on total tool calls per chat turn.  When hit, the
    # main loop forces a final reply from the observations and
    # bails.  12 matches the existing
    # ``max_tool_calls_per_turn`` default.
    max_tool_calls_per_turn: int = 12

    # ── Synthesize nudge threshold ─────────────────────────────────
    # After this many tool calls in a turn, inject a "please wrap
    # up and produce a text reply" nudge (one-shot per turn).  8
    # matches ``synthesize_nudge_threshold``.
    synthesize_nudge_threshold: int = 8

    # ── Loop detectors (mirror hermes' 3-way split) ────────────────
    # exact_failure: same tool + same args + failed N times in a row.
    # hermes' defaults: warn 2, block 5.
    exact_failure_warn_after: int = 3
    exact_failure_block_after: int = 5

    # same_tool_failure: same tool failed N times in the turn
    # (regardless of args).  We model the hard-stop as "halt" not
    # "block" — it's the only decision that ends the turn.
    same_tool_failure_warn_after: int = 4
    same_tool_failure_halt_after: int = 6

    # no_progress: idempotent tool returned the same result N times.
    # Only triggers for tools in ``idempotent_tools``; mutating
    # tools never trigger this detector.
    no_progress_warn_after: int = 3
    no_progress_block_after: int = 5

    # ── Feature toggles ────────────────────────────────────────────
    # When False, the controller only warns — it never blocks or
    # halts.  Useful for autonomous tasks where the model is given
    # a real budget.  The chat path keeps the more aggressive
    # defaults above.
    hard_stop_enabled: bool = True

    # When False, even warnings are silent (decisions still record
    # state, but the message field is empty).  Mostly a test hook.
    warnings_enabled: bool = True

    # ── Tool classification ────────────────────────────────────────
    idempotent_tools: frozenset[str] = field(
        default_factory=lambda: DEFAULT_IDEMPOTENT_TOOLS
    )
    mutating_tools: frozenset[str] = field(
        default_factory=lambda: DEFAULT_MUTATING_TOOLS
    )

    # ── Mutating-tool multiplier ───────────────────────────────────
    # The per-tool cumulative cap is multiplied by this for tools
    # classified as mutating.  Default 0.5 means mutating tools
    # have half the threshold of idempotent ones (2 vs 4 for the
    # default caps).  Set to 1.0 to disable the split.
    mutating_threshold_multiplier: float = 0.5

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any] | None
    ) -> "ToolCallGuardrailConfig":
        """Build a config from a dict (e.g. yaml / pydantic section).

        Unknown keys are ignored.  Malformed values fall back to the
        default.  This is the only intended construction path for
        production callers; tests should construct the dataclass
        directly for explicitness.
        """
        if not isinstance(data, Mapping):
            return cls()
        defaults = cls()

        def _int(name: str, default: int) -> int:
            v = data.get(name)
            if v is None:
                return default
            try:
                parsed = int(v)
            except (TypeError, ValueError):
                return default
            return parsed if parsed >= 1 else default

        def _bool(name: str, default: bool) -> bool:
            v = data.get(name)
            if v is None:
                return default
            if isinstance(v, bool):
                return v
            if isinstance(v, str):
                lower = v.strip().lower()
                if lower in ("1", "true", "yes", "on"):
                    return True
                if lower in ("0", "false", "no", "off"):
                    return False
                # Unrecognised string — fall back to default rather
                # than guessing.
                return default
            return bool(v)

        def _float(name: str, default: float) -> float:
            v = data.get(name)
            if v is None:
                return default
            try:
                parsed = float(v)
            except (TypeError, ValueError):
                return default
            return parsed if 0.0 < parsed <= 10.0 else default

        def _frozenset(name: str, default: frozenset[str]) -> frozenset[str]:
            v = data.get(name)
            if v is None:
                return default
            if isinstance(v, str):
                items = [s.strip() for s in v.split(",") if s.strip()]
            elif isinstance(v, (list, tuple, set)):
                items = [str(s).strip() for s in v if str(s).strip()]
            else:
                return default
            return frozenset(items)

        return cls(
            max_tools_per_batch=_int(
                "max_tools_per_batch", defaults.max_tools_per_batch
            ),
            cumulative_tool_cap=_int(
                "cumulative_tool_cap", defaults.cumulative_tool_cap
            ),
            max_tool_calls_per_turn=_int(
                "max_tool_calls_per_turn", defaults.max_tool_calls_per_turn
            ),
            synthesize_nudge_threshold=_int(
                "synthesize_nudge_threshold", defaults.synthesize_nudge_threshold
            ),
            exact_failure_warn_after=_int(
                "exact_failure_warn_after", defaults.exact_failure_warn_after
            ),
            exact_failure_block_after=_int(
                "exact_failure_block_after", defaults.exact_failure_block_after
            ),
            same_tool_failure_warn_after=_int(
                "same_tool_failure_warn_after",
                defaults.same_tool_failure_warn_after,
            ),
            same_tool_failure_halt_after=_int(
                "same_tool_failure_halt_after",
                defaults.same_tool_failure_halt_after,
            ),
            no_progress_warn_after=_int(
                "no_progress_warn_after", defaults.no_progress_warn_after
            ),
            no_progress_block_after=_int(
                "no_progress_block_after", defaults.no_progress_block_after
            ),
            hard_stop_enabled=_bool(
                "hard_stop_enabled", defaults.hard_stop_enabled
            ),
            warnings_enabled=_bool(
                "warnings_enabled", defaults.warnings_enabled
            ),
            idempotent_tools=_frozenset(
                "idempotent_tools", defaults.idempotent_tools
            ),
            mutating_tools=_frozenset(
                "mutating_tools", defaults.mutating_tools
            ),
            mutating_threshold_multiplier=_float(
                "mutating_threshold_multiplier",
                defaults.mutating_threshold_multiplier,
            ),
        )

    def effective_cumulative_cap(self, tool_name: str) -> int:
        """Return the per-tool cumulative cap for ``tool_name``,
        taking the mutating multiplier into account.

        Idempotent tools get the full ``cumulative_tool_cap``.
        Mutating AND unknown tools get the mutating multiplier
        applied — unknown defaults to the conservative cap
        because unknown != safe.
        """
        if tool_name in self.idempotent_tools:
            return self.cumulative_tool_cap
        return max(1, int(self.cumulative_tool_cap * self.mutating_threshold_multiplier))


# ── Signature / decision types ────────────────────────────────────────


@dataclass(frozen=True)
class ToolCallSignature:
    """Stable, non-reversible identity for a tool name + canonical args.

    Two calls produce the same signature iff they target the same
    tool with semantically equal arguments (key-order independent,
    defaults stripped).  Used as the dedup key for ``exact_failure``
    and ``no_progress`` detectors.
    """

    tool_name: str
    args_hash: str

    @classmethod
    def from_call(
        cls, tool_name: str, args: Mapping[str, Any] | None
    ) -> "ToolCallSignature":
        return cls(
            tool_name=tool_name,
            args_hash=_sha256(canonical_tool_args(args or {})),
        )

    def to_metadata(self) -> dict[str, str]:
        return {"tool_name": self.tool_name, "args_hash": self.args_hash}


@dataclass(frozen=True)
class ToolGuardrailDecision:
    """Decision returned by the controller's gates.

    The four action values:

    * ``allow`` — proceed normally.
    * ``warn``  — proceed, but the runtime should append guidance
                  to the tool result so the model sees it.
    * ``block`` — refuse this single call; the runtime should
                  inject a synthetic tool_result with the decision
                  message so the model knows it was refused.
    * ``halt``  — stop the turn; the runtime should produce a
                  final reply from the observations and break.
    """

    action: str = "allow"
    code: str = "allow"
    message: str = ""
    tool_name: str = ""
    count: int = 0
    signature: ToolCallSignature | None = None

    @property
    def allows_execution(self) -> bool:
        return self.action in {"allow", "warn"}

    @property
    def should_halt(self) -> bool:
        """True only for ``halt`` — the runtime should break the loop.

        ``block`` refuses the current call (runtime injects a
        synthetic tool result) but the turn continues.  This split
        matters when ``hard_stop_enabled`` is False: the controller
        may downgrade a halt to a block, and the runtime then
        gets to decide whether to keep going.
        """
        return self.action == "halt"

    def to_metadata(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "action": self.action,
            "code": self.code,
            "message": self.message,
            "tool_name": self.tool_name,
            "count": self.count,
        }
        if self.signature is not None:
            data["signature"] = self.signature.to_metadata()
        return data


# ── Helpers ───────────────────────────────────────────────────────────


def canonical_tool_args(args: Mapping[str, Any]) -> str:
    """Return sorted compact JSON for parsed tool arguments.

    Raises ``TypeError`` on non-mapping input — callers should
    coerce first via ``_coerce_args``.  We raise rather than
    silently JSON-encoding a string, because the resulting
    signature key would be junk (a quoted literal) and the
    caller has clearly violated the contract.
    """
    if not isinstance(args, Mapping):
        raise TypeError(
            f"canonical_tool_args expected a mapping, got {type(args).__name__}"
        )
    return json.dumps(
        args,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def classify_tool_failure(
    tool_name: str, result: Any
) -> tuple[bool, str]:
    """Best-effort detector for whether a tool result represents a failure.

    Mirrors the heuristics used inline in ``commander.py``'s
    post-execution path: a result containing ``"error"`` /
    ``"failed"`` / starting with ``Error`` is treated as failed.

    Production callers can always pass ``failed=`` explicitly to
    ``after_call`` to override the detector (e.g. when the runtime
    already knows the tool returned an exception).
    """
    if result is None:
        return False, ""

    if isinstance(result, Mapping):
        if result.get("ok") is False:
            return True, str(result.get("error", "[ok=False]"))
        if "error" in result and result.get("error"):
            return True, f" {result['error']}"[:120]

    if not isinstance(result, str):
        try:
            result = json.dumps(result, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            result = str(result)

    head = result[:500].lower()
    if '"error"' in head or '"failed"' in head or result.startswith("Error"):
        return True, " [error]"

    return False, ""


def toolguard_synthetic_result(decision: ToolGuardrailDecision) -> str:
    """Build a synthetic ``role=tool`` content string for a blocked call.

    The shape is JSON with an ``error`` field and a ``guardrail``
    sub-object so the model can recognise it as a refusal (not a
    real tool result) and adjust its plan.
    """
    return json.dumps(
        {
            "error": decision.message or f"Blocked by guardrail: {decision.code}",
            "guardrail": decision.to_metadata(),
        },
        ensure_ascii=False,
    )


def append_toolguard_guidance(
    result: Any, decision: ToolGuardrailDecision
) -> str:
    """Append runtime guidance to a tool result's content.

    Used for ``warn`` and ``halt`` decisions — the model's view of
    the result includes the guardrail message so it can self-correct
    on the next round.  ``halt`` is labelled distinctly so the model
    knows the turn is over.
    """
    if decision.action not in {"warn", "halt"} or not decision.message:
        return result if isinstance(result, str) else json.dumps(
            result, ensure_ascii=False, default=str
        )
    label = "Tool loop hard stop" if decision.action == "halt" else "Tool loop warning"
    suffix = (
        f"\n\n[{label}: {decision.code}; count={decision.count}; "
        f"{decision.message}]"
    )
    if isinstance(result, str):
        return result + suffix
    return json.dumps(result, ensure_ascii=False, default=str) + suffix


# ── Controller ─────────────────────────────────────────────────────────


class ToolCallGuardrailController:
    """Per-turn controller for repeated failed / non-progressing tool calls.

    Lifecycle:

    1. Construct once per turn (``AgentConfig`` may keep a long-lived
       controller that gets ``reset_for_turn`` between turns).
    2. Before each call, ask the controller: ``before_call(name, args)``.
       If it returns a decision with ``should_halt``, the runtime
       should stop the turn.  If it returns ``block``, refuse this
       call with a synthetic result.  ``warn`` proceeds.
    3. After the call, observe the result: ``after_call(name, args,
       result, failed=...)``.  The decision may upgrade (e.g. a
       successful call reduces the failure counter; a failing call
       may push the controller into ``halt``).
    4. The runtime reads ``halt_decision`` between rounds to know
       whether the latest ``after_call`` already ended the turn.
    """

    def __init__(self, config: ToolCallGuardrailConfig | None = None) -> None:
        self.config = config or ToolCallGuardrailConfig()
        self.reset_for_turn()

    def reset_for_turn(self) -> None:
        """Drop all per-turn state.  Idempotent — safe to call twice."""
        self._exact_failure_counts: dict[ToolCallSignature, int] = {}
        self._same_tool_failure_counts: dict[str, int] = {}
        self._total_call_counts: dict[str, int] = {}
        self._no_progress: dict[ToolCallSignature, tuple[str, int]] = {}
        self._halt_decision: ToolGuardrailDecision | None = None

    @property
    def halt_decision(self) -> ToolGuardrailDecision | None:
        """The most recent decision that should end the turn, if any.

        Set by ``before_call`` (for hard ``block``/``halt``) or
        ``after_call`` (when a call's failure pushed the controller
        over the halt threshold).  The runtime checks this between
        rounds to know when to stop.
        """
        return self._halt_decision

    def _set_halt(self, decision: ToolGuardrailDecision) -> None:
        """Record a ``halt`` decision.  Only the first halt per turn
        is kept — subsequent halts are silently dropped so the
        runtime gets a stable "why did we stop" signal.
        """
        if decision.action == "halt" and self._halt_decision is None:
            self._halt_decision = decision

    # ── before_call ────────────────────────────────────────────────

    def before_call(
        self, tool_name: str, args: Mapping[str, Any] | None
    ) -> ToolGuardrailDecision:
        """Gate a tool call BEFORE it executes.

        Returns a decision the runtime must honour:

        * ``allow`` / ``warn`` → proceed
        * ``block`` → refuse this call (synthetic result)
        * ``halt``  → refuse AND end the turn

        The cross-phase cumulative cap check lives here too.  It
        does not require a prior ``after_call`` — any tool that
        already shows up ``cumulative_tool_cap`` times in the
        history gets refused on its next call, regardless of
        whether the calls were successful.
        """
        args = _coerce_args(args)
        signature = ToolCallSignature.from_call(tool_name, args)

        # ── Cross-phase cumulative cap ────────────────────────────
        # Different threshold for mutating tools.
        # When hard_stop_enabled=True: refuse AND end the turn (halt).
        # When hard_stop_enabled=False: still refuse this call (block),
        # but don't auto-end the turn — the runtime decides.
        cap = self.config.effective_cumulative_cap(tool_name)
        current_count = self._same_tool_call_count(tool_name)
        if current_count >= cap:
            if self.config.hard_stop_enabled:
                action = "halt"
            else:
                action = "block"
            decision = ToolGuardrailDecision(
                action=action,
                code="cumulative_cap",
                message=(
                    f"工具 {tool_name} 在本轮已调用 {current_count} 次，"
                    f"超过本轮上限 {cap}。请换工具 / 改用其他方式 / "
                    "直接基于已有工具结果用中文给出最终答案。"
                ),
                tool_name=tool_name,
                count=current_count,
                signature=signature,
            )
            self._set_halt(decision)
            return decision

        # ── Exact-failure block ───────────────────────────────────
        if self.config.hard_stop_enabled:
            exact = self._exact_failure_counts.get(signature, 0)
            if exact >= self.config.exact_failure_block_after:
                decision = ToolGuardrailDecision(
                    action="block",
                    code="exact_failure_block",
                    message=(
                        f"Blocked {tool_name}: the same call failed "
                        f"{exact} times with identical arguments. "
                        "Stop retrying it unchanged; change strategy or "
                        "explain the blocker."
                    ),
                    tool_name=tool_name,
                    count=exact,
                    signature=signature,
                )
                self._set_halt(decision)
                return decision

        # ── No-progress block (idempotent only) ───────────────────
        if self.config.hard_stop_enabled and self._is_idempotent(tool_name):
            record = self._no_progress.get(signature)
            if record is not None:
                _result_hash, repeat_count = record
                if repeat_count >= self.config.no_progress_block_after:
                    decision = ToolGuardrailDecision(
                        action="block",
                        code="no_progress_block",
                        message=(
                            f"Blocked {tool_name}: this read-only call "
                            f"returned the same result {repeat_count} times. "
                            "Stop repeating it unchanged; use the result "
                            "already provided or try a different query."
                        ),
                        tool_name=tool_name,
                        count=repeat_count,
                        signature=signature,
                    )
                    self._set_halt(decision)
                    return decision

        return ToolGuardrailDecision(
            tool_name=tool_name, signature=signature
        )

    # ── after_call ─────────────────────────────────────────────────

    def after_call(
        self,
        tool_name: str,
        args: Mapping[str, Any] | None,
        result: Any,
        *,
        failed: bool | None = None,
    ) -> ToolGuardrailDecision:
        """Observe a tool call's result.  May upgrade the decision to
        ``warn`` or ``halt`` based on the post-call state.

        The runtime passes ``failed=`` explicitly when it already
        knows (e.g. an exception was raised).  When omitted, the
        controller uses :func:`classify_tool_failure` as a fallback.
        """
        args = _coerce_args(args)
        signature = ToolCallSignature.from_call(tool_name, args)
        # Always bump the total-call counter, before any branch.
        self._total_call_counts[tool_name] = (
            self._total_call_counts.get(tool_name, 0) + 1
        )
        if failed is None:
            failed, _ = classify_tool_failure(tool_name, result)

        if failed:
            exact_count = self._exact_failure_counts.get(signature, 0) + 1
            self._exact_failure_counts[signature] = exact_count
            self._no_progress.pop(signature, None)

            same_count = self._same_tool_failure_counts.get(tool_name, 0) + 1
            self._same_tool_failure_counts[tool_name] = same_count

            if (
                self.config.hard_stop_enabled
                and same_count >= self.config.same_tool_failure_halt_after
            ):
                decision = ToolGuardrailDecision(
                    action="halt",
                    code="same_tool_failure_halt",
                    message=(
                        f"工具 {tool_name} 在本轮已失败 {same_count} 次，"
                        "超过本轮上限。请停止重复该工具路径，"
                        "换一种方法或直接给出答案。"
                    ),
                    tool_name=tool_name,
                    count=same_count,
                    signature=signature,
                )
                self._set_halt(decision)
                return decision

            if (
                self.config.warnings_enabled
                and exact_count >= self.config.exact_failure_warn_after
            ):
                return ToolGuardrailDecision(
                    action="warn",
                    code="exact_failure_warn",
                    message=(
                        f"{tool_name} has failed {exact_count} times with "
                        "identical arguments. This looks like a loop; "
                        "inspect the error and change strategy."
                    ),
                    tool_name=tool_name,
                    count=exact_count,
                    signature=signature,
                )

            if (
                self.config.warnings_enabled
                and same_count >= self.config.same_tool_failure_warn_after
            ):
                return ToolGuardrailDecision(
                    action="warn",
                    code="same_tool_failure_warn",
                    message=(
                        f"{tool_name} has failed {same_count} times "
                        "this turn. Change approach before retrying."
                    ),
                    tool_name=tool_name,
                    count=same_count,
                    signature=signature,
                )

            return ToolGuardrailDecision(
                tool_name=tool_name,
                count=exact_count,
                signature=signature,
            )

        # Success path — clear failure counters, maybe warn no_progress.
        self._exact_failure_counts.pop(signature, None)
        self._same_tool_failure_counts.pop(tool_name, None)

        if not self._is_idempotent(tool_name):
            self._no_progress.pop(signature, None)
            return ToolGuardrailDecision(
                tool_name=tool_name, signature=signature
            )

        result_hash = _result_hash(result)
        previous = self._no_progress.get(signature)
        repeat_count = 1
        if previous is not None and previous[0] == result_hash:
            repeat_count = previous[1] + 1
        self._no_progress[signature] = (result_hash, repeat_count)

        if (
            self.config.warnings_enabled
            and repeat_count >= self.config.no_progress_warn_after
        ):
            return ToolGuardrailDecision(
                action="warn",
                code="no_progress_warn",
                message=(
                    f"{tool_name} returned the same result "
                    f"{repeat_count} times. Use the result already "
                    "provided or change the query."
                ),
                tool_name=tool_name,
                count=repeat_count,
                signature=signature,
            )

        return ToolGuardrailDecision(
            tool_name=tool_name, count=repeat_count, signature=signature
        )

    # ── Internal state queries ─────────────────────────────────────

    def _same_tool_call_count(self, tool_name: str) -> int:
        """Total times ``tool_name`` has been observed this turn
        (success + failure, by name only — args don't matter).
        """
        return self._total_call_counts.get(tool_name, 0)

    def _is_idempotent(self, tool_name: str) -> bool:
        """Return True for read-only / safe-to-repeat tools.

        A tool is idempotent iff it's explicitly in the
        idempotent set.  Tools in the mutating set are NOT
        idempotent.  Tools in NEITHER set default to NOT
        idempotent — a conservative default.  Unknown != safe:
        the cost of a false positive (an extra early cap on a
        legitimate call) is much lower than the cost of a
        false negative (letting a model spam an unknown tool
        that turns out to be destructive).
        """
        if tool_name in self.config.idempotent_tools:
            return True
        return False


# ── Private helpers ───────────────────────────────────────────────────


def _coerce_args(args: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return args if isinstance(args, Mapping) else {}


def _result_hash(result: Any) -> str:
    """Stable hash for a tool result, suitable for no-progress dedup.

    Tries to parse the result as JSON first (so semantically equal
    objects with different key orders hash the same), then falls
    back to the raw stringification.
    """
    if isinstance(result, str):
        try:
            import json as _json

            parsed = _json.loads(result)
        except (ValueError, TypeError):
            return _sha256(result)
    else:
        parsed = result
    try:
        canonical = json.dumps(
            parsed,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    except TypeError:
        canonical = str(parsed)
    return _sha256(canonical)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
