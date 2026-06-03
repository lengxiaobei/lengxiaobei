"""Agent loop background services for LengXiaobei.

After the Commander + AgentLoop merge, the multi-turn conversation loop
lives in Commander. This module retains:
- Tool registration container (register_tool, tool_specs)
- Background tasks (goal check, memory promotion)
- BrainHooks integration
- Status reporting

The actual message handling is done by Commander._agent_loop().
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from backend.core.agent_types import AgentConfig, ToolSpec


class AgentLoop:
    """Tool container and background task manager.

    Does NOT handle messages directly — that's Commander's job.
    Provides tool registration, background loops, and status.
    """

    def __init__(
        self,
        memory: Any = None,
        config: AgentConfig | None = None,
        llm_completer: Any = None,
        tools: dict[str, Any] | None = None,
        logger: Any = None,
        brain_hooks: Any = None,
        trace_backend: Any = None,
        context_compressor: Any = None,
        fact_extractor: Any = None,
    ) -> None:
        self.memory = memory
        self.config = config or AgentConfig()
        self.tools: dict[str, Any] = tools or {}
        self.tool_specs: dict[str, ToolSpec] = {}
        self.llm_completer = llm_completer
        self.logger = logger or self._make_logger()
        self.brain_hooks = brain_hooks
        self.trace = trace_backend
        self.context_compressor = context_compressor
        self.fact_extractor = fact_extractor

        # Runtime state
        self._turn_count: int = 0
        self._session_started_at: float = time.time()
        self._last_activity_at: float = time.time()
        self._active_goals: list[dict[str, Any]] = []

        # Background tasks
        self._bg_tasks: list[asyncio.Task] = []
        self._running = False

    # ── Background task management ────────────────────────────────

    async def run(self) -> None:
        """Start background loops (goal check, memory promotion)."""
        self._running = True
        self._bg_tasks = [
            asyncio.create_task(self._goal_check_loop()),
            asyncio.create_task(self._memory_promotion_loop()),
        ]
        self.logger.info("AgentLoop background tasks started")

    async def stop(self) -> None:
        self._running = False
        for t in self._bg_tasks:
            t.cancel()
        self.logger.info("AgentLoop background tasks stopped")

    # ── Tool registration ─────────────────────────────────────────

    def register_tool(
        self, name: str, fn: Any, *, description: str | None = None,
        category: str = "general", input_schema: dict[str, Any] | None = None,
    ) -> None:
        self.tools[name] = fn
        doc = description or (getattr(fn, "__doc__", "") or "").strip().split("\n")[0]
        self.tool_specs[name] = ToolSpec(
            name=name, description=doc or "", category=category, input_schema=input_schema or {},
        )

    # ── Goal tracking ─────────────────────────────────────────────

    async def _goal_check_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.config.goal_check_interval_seconds)
            if self.memory and not self._active_goals:
                self._load_goals()
            self.logger.debug("goal check done, %d active goals", len(self._active_goals))

    def _load_goals(self) -> None:
        if not self.memory:
            return
        stored = self.memory.search("goal:", limit=10, node_types=["goal"])
        if stored:
            self._active_goals = [s.get("metadata", s) for s in stored]
        else:
            self._active_goals = []

    # ── Memory maintenance ────────────────────────────────────────

    async def _memory_promotion_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.config.memory_promotion_interval_seconds)
            try:
                self._promote_memory()
                if self.memory:
                    pruned = self.memory.prune(keep_count=self.config.prune_threshold)
                    if pruned > 0:
                        self.logger.info("memory pruned %d nodes", pruned)
            except Exception as exc:
                self.logger.warning("memory promotion failed: %s", exc)

    def _promote_memory(self) -> None:
        if not self.memory:
            return
        recent = self.memory.list_recent(limit=100, node_types=["conversation"])
        for node in recent:
            meta = node.get("metadata", {})
            interactions = meta.get("interactions", 0)
            if interactions > 3:
                self.memory.update_node(
                    node["id"],
                    node_type="important",
                    metadata={**meta, "promoted": True},
                )

    # ── Status ────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        memory_count = 0
        if self.memory and hasattr(self.memory, "count"):
            try:
                memory_count = self.memory.count()
            except Exception:
                pass
        return {
            "running": self._running,
            "turn_count": self._turn_count,
            "session_seconds": round(time.time() - self._session_started_at, 1),
            "idle_seconds": round(time.time() - self._last_activity_at, 1),
            "active_goals": len(self._active_goals),
            "memory_count": memory_count,
            "tools_registered": len(self.tools),
            "tool_names": sorted(self.tools),
        }

    @staticmethod
    def _make_logger() -> Any:
        import logging
        return logging.getLogger("agent_loop")
