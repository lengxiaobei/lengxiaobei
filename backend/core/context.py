"""Shared runtime context for the YourAgent refactor.

参考来源：
- OpenClaw：把入口、会话、工具注册表和收束到一个 runtime boundary。
- OpenHuman：把 memory tree / vector / graph / sync 作为长期记忆血脉挂入上下文。
- Hermes：把反思和 SKILL.md playbook 边界收束到明确的内部接口，避免散落全局状态。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if False:  # TYPE_CHECKING
    from backend.autonomy.context_compressor import ContextCompressor
    from backend.autonomy.fact_extractor import FactExtractor
    from backend.autonomy.task_runner import TaskRunner
    from backend.core.commander import Commander
    from backend.core.dispatcher import Dispatcher
    from backend.core.llm.router import ProviderRouter
    from backend.core.session import SessionManager
    from backend.skills import SkillLibrary
    from backend.memory.curator import MemoryCurator
    from backend.memory.graph_store import GraphStore
    from backend.memory.hooks import MemoryHooks
    from backend.memory.sqlite_backend import SQLiteBackend
    from backend.memory.sync.manager import SyncManager
    from backend.memory.tree import MemoryTree
    from backend.memory.vector_store import VectorStore
    from backend.tools.mcp_client import MCPManager
    from backend.tools.registry import ToolRegistry
    from backend.utils.task_queue import RuntimeScheduler


@dataclass
class RuntimeEvent:
    """轻量事件对象，参考 OpenClaw event bus 与 Hermes 轨迹记录。"""

    type: str
    payload: dict[str, Any]
    ts: float


@dataclass
class RuntimeContext:
    """应用级依赖容器。

    这个对象替代散落的全局变量：Gateway/API/Channel 只依赖 RuntimeContext，
    具体实现可替换，符合 OpenClaw 的接入边界和 OpenHuman 的数据边界思想。
    """

    project_root: Path
    data_dir: Path
    sqlite: SQLiteBackend
    memory: MemoryTree
    vector_store: VectorStore
    graph_store: GraphStore
    sync_manager: SyncManager
    tools: ToolRegistry
    dispatcher: Dispatcher
    commander: Commander
    scheduler: RuntimeScheduler
    started_at: float
    logger: logging.Logger
    llm_router: ProviderRouter | None = None
    mcp_manager: MCPManager | None = None
    memory_hooks: MemoryHooks | None = None
    session_manager: SessionManager | None = None
    context_compressor: ContextCompressor | None = None
    fact_extractor: FactExtractor | None = None
    memory_curator: MemoryCurator | None = None
    user_profile: Any | None = None
    # Hermes-style SKILL.md library — the only active skill system.
    skill_library: "SkillLibrary | None" = None
    # v2 autonomy MicroTask runner.  Optional so legacy deploys that
    # don't wire it still construct a RuntimeContext cleanly.
    task_runner: "TaskRunner | None" = None
    last_activity_at: float = 0.0
    events: list[RuntimeEvent] = field(default_factory=list)

    def touch_activity(self, source: str = "user") -> None:
        """记录用户/通道活跃时间，供自主调度 idle 门控使用。"""
        import time

        self.last_activity_at = time.time()
        self.emit("runtime.activity", {"source": source})

    def emit(self, event_type: str, payload: dict[str, Any]) -> RuntimeEvent:
        """记录内部事件，参考 Hermes 执行轨迹与 OpenClaw 网关事件流。"""
        import time

        event = RuntimeEvent(type=event_type, payload=payload, ts=time.time())
        self.events.append(event)
        del self.events[:-500]
        return event
