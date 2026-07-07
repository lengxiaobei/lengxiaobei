"""Concurrency tests for chat dispatch via Commander.

Targets the earlier "5 concurrent chats only return 4" bug.  Uses
``asyncio.gather`` directly against the commander (no HTTP) so the
test is deterministic and avoids LLM costs by stubbing the completer.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from backend.core.commander import Commander
from backend.core.dispatcher import Dispatcher
from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree
from backend.skills import SkillLibrary
from backend.tools.registry import ToolRegistry
from backend.utils.logger import get_logger


def _build_commander(tmp_path: Path) -> Commander:
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    library = SkillLibrary(tmp_path / "skills")
    tools = ToolRegistry(tmp_path, memory=memory, skill_library=library)
    dispatcher = Dispatcher(tools, get_logger("test"), sqlite=sqlite)

    async def llm(prompt: str, system: str = "", history=None) -> str:
        # Echo back the user content so the test can verify per-call
        # independence (no cross-contamination between concurrent turns).
        msg = (history or [{"role": "user", "content": prompt}])[-1]
        return f"reply for: {msg.get('content','')[:60]}"

    return Commander(
        dispatcher=dispatcher, memory=memory, logger=get_logger("test"),
        tool_registry=tools, llm_completer=llm,
        trace_backend=sqlite, skill_library=library,
    )


def test_concurrent_chats_all_get_independent_replies(tmp_path):
    """5 concurrent handle_message calls each return their own marker."""
    commander = _build_commander(tmp_path)
    msgs = [f"probe_marker_{i}" for i in range(5)]

    async def _run():
        return await asyncio.gather(*(commander.handle_message(m) for m in msgs))

    results = asyncio.run(_run())
    assert len(results) == 5
    for i, r in enumerate(results):
        assert msgs[i] in r["text"], (
            f"reply {i} doesn't contain its marker; cross-talk?"
        )


def test_concurrent_chats_all_persist_runs(tmp_path):
    """Every concurrent turn lands in the agent_runs table."""
    commander = _build_commander(tmp_path)
    msgs = [f"persist_{i}" for i in range(8)]

    async def _run():
        await asyncio.gather(*(commander.handle_message(m) for m in msgs))

    asyncio.run(_run())

    with commander.trace.connect() as conn:
        rows = conn.execute(
            "SELECT user_message FROM agent_runs WHERE user_message LIKE 'persist_%'"
        ).fetchall()
    seen = sorted(r["user_message"] for r in rows)
    assert seen == sorted(msgs), f"missing: {set(msgs) - set(seen)}"
