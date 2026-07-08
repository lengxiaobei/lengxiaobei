"""Tool dispatcher with a clear governance boundary.

Commander chooses tool calls; Dispatcher executes them and returns normalized
observations while preserving internal success/failure evidence.
"""

from __future__ import annotations

import inspect
import time
from dataclasses import dataclass
from typing import Any

from backend.core.tool_calling import normalize_tool_args


@dataclass
class ToolObservation:
    """Normalized tool execution result."""

    ok: bool
    tool: str
    result: Any = None
    error: str | None = None
    elapsed_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "tool": self.tool, "result": self.result, "error": self.error, "elapsed_ms": self.elapsed_ms}


class Dispatcher:
    """Centralized tool dispatcher with bounded internal traces."""

    def __init__(self, tools: Any, logger: Any, sqlite: Any | None = None):
        self.tools = tools
        self.logger = logger
        self.sqlite = sqlite
        self.trace: list[dict[str, Any]] = []

    async def dispatch(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = normalize_tool_args(name, args)
        started = time.perf_counter()
        tool = self.tools.get(name)
        if tool is None:
            observation = ToolObservation(False, name, error=f"unknown tool: {name}")
            self._record(observation, args)
            return observation.as_dict()
        try:
            result = tool(**args)
            if inspect.isawaitable(result):
                result = await result
            observation = ToolObservation(
                self._result_ok(result),
                name,
                result=result,
                elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            )
        except Exception as exc:
            self.logger.exception("tool failed: %s", name)
            observation = ToolObservation(False, name, error=str(exc), elapsed_ms=round((time.perf_counter() - started) * 1000, 3))
        self._record(observation, args)
        return observation.as_dict()

    def recent_traces(self, limit: int = 50) -> list[dict[str, Any]]:
        return list(reversed(self.trace[-limit:]))

    def _record(self, observation: ToolObservation, args: dict[str, Any]) -> None:
        """Keep lightweight in-process traces for immediate diagnostics."""
        trace = {"args": args, "created_at": time.time(), **observation.as_dict()}
        self.trace.append(trace)
        self.trace = self.trace[-200:]  # Keep last 200 traces

    @staticmethod
    def _result_ok(result: Any) -> bool:
        """Honor business-level failure payloads from tools.

        A tool call is not successful merely because the Python function
        returned. Tools can report semantic failure as {"ok": false};
        dispatcher traces and autonomy must preserve that.
        """
        if not isinstance(result, dict):
            return True
        if result.get("ok") is False:
            return False
        status = str(result.get("status") or "").lower()
        return status not in {"error", "failed", "failure", "not_found", "unavailable"}
