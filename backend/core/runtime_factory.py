"""Runtime factory shared by FastAPI and legacy Flask compatibility routes."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from backend.config import get_settings
from backend.core.commander import Commander
from backend.core.context import RuntimeContext
from backend.core.dispatcher import Dispatcher
from backend.core.llm_loop_round import LLMCallFailedError
from backend.core.agent_types import AgentConfig
from backend.core.runtime_tools import register_dispatcher_tools
from backend.skills import SkillLibrary
from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree
from backend.memory.user_profile import UserProfileManager
from backend.memory.vector_store import VectorStore
from backend.memory.curator import MemoryCurator
from backend.tools.registry import ToolRegistry
from backend.core.llm.router import get_router
from backend.memory.hooks import get_memory_hooks, MemoryHooks
from backend.core.context_compression import ContextCompressor
from backend.memory.fact_extractor import FactExtractor
from backend.core.session import get_session_manager
from backend.utils.logger import get_logger
from backend.utils.task_queue import RuntimeScheduler


_logger = get_logger(__name__)


def build_runtime(
    project_root: Path | None = None,
    data_dir: Path | None = None,
    logger_name: str = "backend.gateway",
) -> RuntimeContext:
    """Build the shared agent runtime once per app process."""
    settings = get_settings()
    root = project_root or settings.project_root
    data = data_dir or settings.data_dir
    logger = get_logger(logger_name)

    sqlite = SQLiteBackend(data / "sqlite" / "agent.db")
    memory_tree = MemoryTree(sqlite)  # VectorStore wired up below
    vector_store = VectorStore(memory_tree, sqlite=sqlite, persist_dir=str(data / "chroma"))
    memory_tree.vector_store = vector_store  # Enable hybrid search
    # SKILL.md playbooks are the only active skill system.
    skill_library = SkillLibrary(data / "skills")
    tools = ToolRegistry(
        root,
        memory=memory_tree,
        vector_store=vector_store,
    )
    dispatcher = Dispatcher(tools=tools, logger=logger, sqlite=sqlite)
    # ── LLM Router ─────────────────────────────────────────────────────
    llm_router = get_router()
    tools.bind(vector_store=vector_store, dispatcher=dispatcher, llm_router=llm_router)

    async def _llm_complete(
        prompt: str,
        system: str = "",
        history: list | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> str:
        messages: list[dict[str, str]] = []
        # Only prepend system if history doesn't already start with a system message
        has_system_in_history = history and history[0].get("role") == "system"
        if system and not has_system_in_history:
            messages.append({"role": "system", "content": system})
        messages.extend(history or [{"role": "user", "content": prompt}])
        result = await llm_router.chat(messages, temperature=temperature, max_tokens=max_tokens)
        if result.get("error"):
            raise LLMCallFailedError(
                "LLM router call failed",
                reason=str(result.get("error_reason") or "unknown"),
            )
        content = str(result.get("content") or "")
        if not content:
            raise RuntimeError("LLM returned empty content")
        return content

    tools.llm_completer = _llm_complete

    # ── Context Compression & Fact Extraction ─────────────────────────
    context_compressor = ContextCompressor(
        llm_completer=_llm_complete,
        max_messages=20,
        keep_recent=6,
    )
    fact_extractor = FactExtractor(
        memory=memory_tree,
        llm_completer=_llm_complete,
        extract_interval=5,
    )

    # ── Memory Curator (主动整理长期记忆) ───────────────────────────
    memory_curator = MemoryCurator(
        sqlite=sqlite,
        memory=memory_tree,
        llm_completer=_llm_complete,
        audit_log_path=data / "memory" / "curator_audit.jsonl",
    )

    # ── Commander (unified handler) ───────────────────────────────────
    agent_config = AgentConfig(
        max_turns_per_session=50,
        recall_limit=12,
        tool_timeout_seconds=30.0,
        memory_promotion_interval_seconds=30 * 60,
        goal_check_interval_seconds=10 * 60,
        prune_threshold=5000,
    )
    user_profile = UserProfileManager(sqlite)
    commander = Commander(
        dispatcher=dispatcher, memory=memory_tree, logger=logger,
        user_profile=user_profile,
        tools={}, tool_registry=tools,
        llm_completer=_llm_complete,
        trace_backend=sqlite, context_compressor=context_compressor,
        fact_extractor=fact_extractor,
        skill_library=skill_library,
        config=agent_config,
    )
    register_dispatcher_tools(commander, dispatcher, tools)

    # ── Memory Hooks ─────────────────────────────────────────────────
    memory_hooks = get_memory_hooks(memory_tree=memory_tree, vector_store=vector_store)
    session_manager = get_session_manager(sqlite=sqlite)

    scheduler = RuntimeScheduler(logger)
    # Reap any agent_runs left stuck in "running" from a previous crash —
    # one-shot on startup so the trace page never lies on first paint.
    try:
        reaped = sqlite.trace_reap_stale_runs(max_age_seconds=600)
        if reaped:
            logger.info("trace watchdog: reaped %d stale 'running' runs on startup", reaped)
    except Exception as exc:  # noqa: BLE001
        logger.warning("trace startup reap failed: %s", exc)

    scheduler.add_interval_job("memory-reindex", 20 * 60, lambda: vector_store.reindex(limit=1000))
    # Periodic trace reaper: anything stuck >5 min gets flipped to ``timeout``
    # so the UI shows the real state instead of a perpetual "running".
    scheduler.add_interval_job(
        "trace-reaper", 5 * 60,
        lambda: sqlite.trace_reap_stale_runs(max_age_seconds=300),
    )
    scheduler.add_interval_job("memory-promotion", 30 * 60, lambda: _run_promotion(memory_hooks, settings))
    # The old SQLite/YAML skill executor has been removed. SKILL.md playbooks
    # are not auto-demoted; failed behavior should become a regression test or
    # a small repair task instead.
    # Memory curator: daily full cycle, plus a quick daily prune of
    # already-archived nodes past the grace period.
    scheduler.add_interval_job("memory-curator", 24 * 60 * 60, lambda: _run_curator(memory_curator))
    scheduler.add_interval_job("memory-curator-prune", 24 * 60 * 60, lambda: memory_curator.prune_archived(grace_days=7))

    runtime = RuntimeContext(
        project_root=root,
        data_dir=data,
        sqlite=sqlite,
        memory=memory_tree,
        vector_store=vector_store,
        tools=tools,
        dispatcher=dispatcher,
        commander=commander,
        scheduler=scheduler,
        llm_router=llm_router,
        memory_hooks=memory_hooks,
        session_manager=session_manager,
        context_compressor=context_compressor,
        fact_extractor=fact_extractor,
        memory_curator=memory_curator,
        user_profile=user_profile,
        skill_library=skill_library,
        started_at=time.time(),
        logger=logger,
        last_activity_at=time.time(),
    )

    return runtime


async def _run_promotion(hooks: MemoryHooks, settings: Any) -> None:
    """Run memory promotion cycle."""
    try:
        memory_md = Path(settings.project_root) / "MEMORY.md"
        await hooks.run_promotion_cycle(str(memory_md))
    except Exception as exc:
        _logger.warning("Memory promotion cycle failed: %s", exc, exc_info=True)


async def _run_curator(curator: MemoryCurator) -> None:
    """Run the daily memory curator cycle."""
    try:
        report = await curator.run_full_cycle()
        _logger.info(
            "memory-curator: merged=%s compressed=%s archived=%s deleted=%s in %.1fms",
            report.get("steps", {}).get("consolidate_duplicates", {}).get("merged", 0),
            report.get("steps", {}).get("compress", {}).get("groups_compressed", 0),
            report.get("steps", {}).get("decay", {}).get("archived", 0),
            report.get("steps", {}).get("prune", {}).get("deleted", 0),
            report.get("elapsed_ms", 0),
        )
    except Exception as exc:
        _logger.warning("memory curator cycle failed: %s", exc, exc_info=True)
