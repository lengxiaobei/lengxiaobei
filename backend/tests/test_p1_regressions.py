"""Regression tests for the two P1 fixes flagged in the 2026-06 review:

1. record_conversation_turn must allow many turns per session_id without
   colliding on the PK.  (Bug: original implementation used session.id
   as the row id; second turn raised UNIQUE constraint failed and the
   exception was swallowed.)

2. tick() must return ``no_runnable_goals`` instead of raising / reviving
   a terminal goal when every goal is in a terminal state.  (Bug: the
   "fall back to all_goals" branch in _select_goal flipped completed /
   abandoned goals to in_progress on manual ticks.)
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from backend.autonomy.loop import AutonomyEngine
from backend.memory.sqlite_backend import SQLiteBackend
from backend.utils.logger import get_logger


def test_record_conversation_turn_accumulates_under_same_session(tmp_path: Path) -> None:
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    session = "sess-aaaa"
    a = sqlite.record_conversation_turn(channel="web", user_message="ping", assistant_message="pong", session_id=session)
    b = sqlite.record_conversation_turn(channel="web", user_message="ping 2", assistant_message="pong 2", session_id=session)
    c = sqlite.record_conversation_turn(channel="web", user_message="ping 3", assistant_message="pong 3", session_id=session)
    # Three distinct row ids, all under the same session_id.
    assert len({a, b, c}) == 3

    # search_sessions returns all three rows when the session-shared
    # content matches.
    hits = sqlite.search_sessions("ping", limit=10)
    assert len(hits) == 3
    assert all(h.get("session_id") == session for h in hits)


def test_tick_returns_no_runnable_goals_when_all_terminal(tmp_path: Path) -> None:
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=None,
        dispatcher=None,
        skill_store=None,
        logger=get_logger("test-autonomy-terminal"),
        cooldown_seconds=0,
        daily_budget=1000,
    )
    # Force every goal into a terminal state.
    for g in engine.state["goals"]:
        g["status"] = "abandoned"
    engine._save_state()

    result = asyncio.run(engine.tick(reason="manual", force=True))
    assert result["status"] == "no_runnable_goals"
    # And nothing got revived.
    statuses = {g["status"] for g in engine.state["goals"]}
    assert statuses == {"abandoned"}


def test_tick_no_runnable_when_mix_of_terminal_statuses(tmp_path: Path) -> None:
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=None,
        dispatcher=None,
        skill_store=None,
        logger=get_logger("test-autonomy-mix"),
        cooldown_seconds=0,
        daily_budget=1000,
    )
    goals = engine.state["goals"]
    assert len(goals) >= 4  # default set is larger; sanity guard
    # Spread across all the "do not run me" statuses to confirm none leak through.
    for idx, status in enumerate(["paused", "auto_paused", "completed", "abandoned"]):
        goals[idx]["status"] = status
    # Mark any remaining as completed so nothing is runnable.
    for g in goals[4:]:
        g["status"] = "completed"
    engine._save_state()

    result = asyncio.run(engine.tick(reason="manual", force=True))
    assert result["status"] == "no_runnable_goals"
    # Nothing transitioned back to in_progress.
    assert not any(g["status"] == "in_progress" for g in engine.state["goals"])
