"""Runtime factory shared by FastAPI and legacy Flask compatibility routes."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from backend.agents.local import LocalAgentHub
from backend.config import get_settings
from backend.autonomy.tools import register_all as register_agent_tools, register_dispatcher_tools
from backend.autonomy.microtask import MicroTaskStore
from backend.autonomy.task_source import TaskDiscovery
from backend.autonomy.task_runner import TaskRunner
from backend.autonomy.worktree import WorktreeManager
from backend.autonomy.llm_patch import make_llm_patch_generator
from backend.core.commander import Commander
from backend.core.context import RuntimeContext
from backend.core.dispatcher import Dispatcher
from backend.core.agent_types import AgentConfig
from backend.skills import SkillLibrary
from backend.memory.graph_store import GraphStore
from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.sync.manager import SyncManager
from backend.memory.tree import MemoryTree
from backend.memory.user_profile import UserProfileManager
from backend.memory.vector_store import VectorStore
from backend.memory.curator import MemoryCurator
from backend.tools.registry import ToolRegistry
from backend.core.llm.router import get_router
from backend.tools.mcp_client import get_mcp_manager, MCPManager
from backend.memory.hooks import get_memory_hooks, MemoryHooks
from backend.autonomy.context_compressor import ContextCompressor
from backend.autonomy.fact_extractor import FactExtractor
from backend.core.session import get_session_manager
from backend.utils.logger import get_logger
from backend.utils.task_queue import RuntimeScheduler


_logger = get_logger(__name__)


def _flag_on(name: str, default: str = "0") -> bool:
    """Truthy env-flag check used by the runtime factory.  Off by default."""
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _register_mcp_tools(mcp_manager: Any, tools: Any) -> None:
    """Register discovered MCP tools into ToolRegistry with proper call wrappers."""
    for tool_name, mcp_tool in mcp_manager.get_tools().items():
        # Capture tool_name in closure default to avoid late-binding issue
        tools.register(tool_name, lambda _name=tool_name, **kw: mcp_manager.call_tool(_name, kw))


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
    graph_store = GraphStore(sqlite)
    sync_manager = SyncManager(memory_tree, sqlite=sqlite)
    # Hermes-style SKILL.md library — the only active skill system.
    skill_library = SkillLibrary(data / "skills")
    agent_roots = [Path(item).expanduser() for item in getattr(settings, "local_agent_roots", [])]
    agent_hub = LocalAgentHub(
        roots=agent_roots or None,
        config_path=Path(settings.local_agents_config).expanduser(),
    )
    tools = ToolRegistry(
        root,
        memory=memory_tree,
        skill_library=skill_library,
        vector_store=vector_store,
        agent_hub=agent_hub,
    )
    dispatcher = Dispatcher(tools=tools, logger=logger, sqlite=sqlite)
    tools.bind(vector_store=vector_store, dispatcher=dispatcher)

    # ── LLM Router ─────────────────────────────────────────────────────
    llm_router = get_router()

    async def _llm_complete(prompt: str, system: str = "", history: list | None = None) -> str:
        messages: list[dict[str, str]] = []
        # Only prepend system if history doesn't already start with a system message
        has_system_in_history = history and history[0].get("role") == "system"
        if system and not has_system_in_history:
            messages.append({"role": "system", "content": system})
        messages.extend(history or [{"role": "user", "content": prompt}])
        result = await llm_router.chat(messages)
        if result.get("error"):
            raise RuntimeError(f"LLM router error: {result['error']}")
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
        audit_log_path=data / "autonomy" / "curator_audit.jsonl",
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
    # Register agent tools on Commander
    register_agent_tools(commander)
    register_dispatcher_tools(commander, dispatcher, tools)

    # ── MCP & Hooks ────────────────────────────────────────────────────
    mcp_manager = get_mcp_manager()
    memory_hooks = get_memory_hooks(memory_tree=memory_tree, vector_store=vector_store)
    session_manager = get_session_manager(sqlite=sqlite)
    _register_mcp_tools(mcp_manager, tools)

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
    scheduler.add_interval_job("mcp-health", 10 * 60, lambda: _check_mcp(mcp_manager))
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
        graph_store=graph_store,
        sync_manager=sync_manager,
        tools=tools,
        dispatcher=dispatcher,
        commander=commander,
        scheduler=scheduler,
        llm_router=llm_router,
        mcp_manager=mcp_manager,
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

    # ── v2 MicroTask runner (autonomy redesign) ──────────────────────
    # Built last so it can borrow the LLM completer that's already wired into
    # the commander.  Optional: if construction fails we log and continue with
    # normal chat; the MicroTask APIs will return unavailable.
    try:
        microtask_store = MicroTaskStore(sqlite)
        discovery = TaskDiscovery(microtask_store, root)
        worktree_mgr = WorktreeManager(root, worktree_root=data / "autonomy" / "worktrees")
        patch_generator = make_llm_patch_generator(_llm_complete)
        runtime.task_runner = TaskRunner(
            store=microtask_store,
            discovery=discovery,
            worktree_manager=worktree_mgr,
            project_root=root,
            patch_generator=patch_generator,
        )
        # Self-running v2 loop is OFF by default. During active product
        # testing, surprise background patch attempts make the system feel
        # untrustworthy and can dirty state while the user is just chatting.
        # The runner is still wired for manual API calls; opt into background
        # ticks explicitly with AUTONOMY_V2_AUTO_TICK=1.
        def _autonomy_v2_tick():
            try:
                outcome = runtime.task_runner.tick()  # type: ignore[union-attr]
                _logger.info(
                    "v2-tick: %s task=%s detail=%s elapsed=%.1fs",
                    outcome.action, outcome.task_id, (outcome.detail or "")[:120],
                    outcome.elapsed_ms / 1000.0,
                )
            except Exception as exc:  # noqa: BLE001
                _logger.warning("v2-tick crashed: %s", exc, exc_info=True)

        def _autonomy_v2_cleanup():
            try:
                removed = worktree_mgr.cleanup_stale(max_age_hours=24)
                if removed:
                    _logger.info("v2-cleanup: removed %d stale worktrees", removed)
            except Exception as exc:  # noqa: BLE001
                _logger.warning("v2-cleanup crashed: %s", exc)

        if _flag_on("AUTONOMY_V2_AUTO_TICK"):
            scheduler.add_interval_job("autonomy-v2-tick", 90, _autonomy_v2_tick)
            scheduler.add_interval_job("autonomy-v2-cleanup", 3600, _autonomy_v2_cleanup)
            logger.info("autonomy v2 auto-tick: ENABLED (AUTONOMY_V2_AUTO_TICK=1)")
        else:
            logger.info("autonomy v2 auto-tick: DISABLED (set AUTONOMY_V2_AUTO_TICK=1 to re-enable)")
    except Exception as exc:  # noqa: BLE001
        _logger.warning("MicroTask runner setup failed; v2 endpoints will 503: %s", exc)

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


async def _check_mcp(manager: MCPManager) -> None:
    """Reconnect any disconnected MCP servers."""
    try:
        for name in manager._servers:
            if not manager.is_connected(name):
                await manager.connect_server(name)
    except Exception as exc:
        _logger.warning("MCP health check failed: %s", exc, exc_info=True)
