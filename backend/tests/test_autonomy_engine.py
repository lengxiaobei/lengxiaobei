import asyncio
from pathlib import Path

from backend.autonomy.loop import AutonomyEngine
from backend.autonomy.impact import build_impact_report
from backend.autonomy.evolver import AutonomyEvolver
from backend.core.dispatcher import Dispatcher
from backend.evolution.skill_store import SkillStore
from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree
from backend.tools.registry import ToolRegistry
from backend.utils.logger import get_logger


class FakeLearner:
    async def learn(self, reference: str, limit: int = 2):
        return [
            {
                "reference": reference,
                "url": "https://example.test/reference",
                "title": "reference note",
                "summary": "useful autonomous learning",
                "ok": True,
            }
        ]


class FakeExecutor:
    def __init__(self, root: Path):
        self.root = root

    async def run_checks(self, include_expensive: bool = False):
        return {"ok": True, "checks": [], "expensive": include_expensive}

    async def write_roadmap(self, content: str):
        path = self.root / "data" / "autonomy" / "roadmap.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return {"ok": True, "result": {"path": str(path)}}

    async def append_changelog(self, content: str):
        return {"ok": True, "result": {"bytes": len(content)}}


async def _run_tick(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    skills = SkillStore(tmp_path / "skills", sqlite=sqlite)
    tools = ToolRegistry(tmp_path, memory=memory, skill_store=skills)
    dispatcher = Dispatcher(tools, get_logger("test-autonomy"), sqlite=sqlite)
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=memory,
        dispatcher=dispatcher,
        skill_store=skills,
        logger=get_logger("test-autonomy"),
    )
    engine.learner = FakeLearner()
    engine.executor = FakeExecutor(tmp_path)
    result = await engine.tick("test")
    return result, engine, memory, skills


def test_autonomy_tick_learns_executes_and_generates_skill(tmp_path: Path):
    result, engine, memory, skills = asyncio.run(_run_tick(tmp_path))

    assert result["status"] == "completed"
    assert result["checks"]["ok"] is True
    # Hermes mode default: skills are auto-approved, not pending
    assert result["draft_skill"]["status"] == "approved"
    assert skills.list(status="approved")
    assert memory.search("autonomous learning", limit=1)
    assert (tmp_path / "data" / "autonomy" / "roadmap.md").exists()
    assert engine.status()["run_count"] == 1
    assert engine.status()["running"] is False
    assert engine.status()["guards"]["daily_budget_used"] == 1


def test_autonomy_scheduled_tick_respects_idle_gate(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    skills = SkillStore(tmp_path / "skills", sqlite=sqlite)
    tools = ToolRegistry(tmp_path, memory=memory, skill_store=skills)
    dispatcher = Dispatcher(tools, get_logger("test-autonomy"), sqlite=sqlite)
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=memory,
        dispatcher=dispatcher,
        skill_store=skills,
        logger=get_logger("test-autonomy"),
        idle_check=lambda: 5,
        idle_seconds=60,
    )

    result = asyncio.run(engine.tick("scheduled autonomy loop"))

    assert result["status"] == "skipped"
    assert result["guard"]["reason"] == "not_idle"
    assert engine.status()["run_count"] == 0


def test_autonomy_scheduled_tick_respects_cooldown_and_budget(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    skills = SkillStore(tmp_path / "skills", sqlite=sqlite)
    tools = ToolRegistry(tmp_path, memory=memory, skill_store=skills)
    dispatcher = Dispatcher(tools, get_logger("test-autonomy"), sqlite=sqlite)
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=memory,
        dispatcher=dispatcher,
        skill_store=skills,
        logger=get_logger("test-autonomy"),
        idle_check=lambda: 999,
        cooldown_seconds=3600,
        daily_budget=1,
    )
    engine.state["last_run_at"] = __import__("time").time() - 10  # 10 seconds ago, well within cooldown

    cooldown = asyncio.run(engine.tick("scheduled autonomy loop"))
    assert cooldown["status"] == "skipped"
    assert cooldown["guard"]["reason"] == "cooldown"

    engine.state["last_run_at"] = 0
    engine.state["daily_budget"] = {"date": __import__("time").strftime("%Y-%m-%d"), "used": 1}
    budget = asyncio.run(engine.tick("scheduled autonomy loop"))
    assert budget["status"] == "skipped"
    assert budget["guard"]["reason"] == "daily_budget_exhausted"


def test_autonomy_scheduled_tick_skips_when_all_goals_auto_paused(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    skills = SkillStore(tmp_path / "skills", sqlite=sqlite)
    tools = ToolRegistry(tmp_path, memory=memory, skill_store=skills)
    dispatcher = Dispatcher(tools, get_logger("test-autonomy"), sqlite=sqlite)
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=memory,
        dispatcher=dispatcher,
        skill_store=skills,
        logger=get_logger("test-autonomy"),
        idle_check=lambda: 999,
    )
    for goal in engine.state["goals"]:
        goal["status"] = "auto_paused"

    result = asyncio.run(engine.tick("scheduled autonomy loop"))

    assert result["status"] == "skipped"
    assert result["guard"]["reason"] == "no_active_goals"


def test_autonomy_manual_tick_does_not_revive_terminal_goals(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    skills = SkillStore(tmp_path / "skills", sqlite=sqlite)
    tools = ToolRegistry(tmp_path, memory=memory, skill_store=skills)
    dispatcher = Dispatcher(tools, get_logger("test-autonomy"), sqlite=sqlite)
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=memory,
        dispatcher=dispatcher,
        skill_store=skills,
        logger=get_logger("test-autonomy"),
    )
    for goal in engine.state["goals"]:
        goal["status"] = "abandoned"

    result = asyncio.run(engine.tick("manual from console"))

    assert result["status"] == "skipped"
    assert result["guard"]["reason"] == "no_active_goals"
    assert {goal["status"] for goal in engine.state["goals"]} == {"abandoned"}


def test_impact_report_does_not_count_self_reports_as_productive():
    report = build_impact_report([
        "data/autonomy/capability_analysis.md",
        "data/autonomy/audit.jsonl",
        "backend/tests/test_new_behavior.py",
        "frontend/src/App.tsx",
    ])

    assert report.self_refs == ["data/autonomy/capability_analysis.md", "data/autonomy/audit.jsonl"]
    assert report.tests_added == ["backend/tests/test_new_behavior.py"]
    assert report.bugs_fixed == ["frontend/src/App.tsx"]
    assert report.is_productive() is True


def test_evolver_treats_executed_but_unproductive_skills_as_stalled():
    evolver = AutonomyEvolver(skill_store=None)
    goal = {
        "id": "native-tool-authority",
        "evidence": [
            {"checks_ok": True, "executed": 1, "impact": {"productive": False}},
            {"checks_ok": True, "executed": 1, "impact": {"productive": False}},
            {"checks_ok": True, "executed": 1, "impact": {"productive": False}},
        ],
    }
    existing = {"steps": [{"tool": "filesystem_write", "args": {}}]}

    assert evolver._assess(goal, existing) == "stalled"


def test_autonomy_reflection_handles_code_change_evidence(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    skills = SkillStore(tmp_path / "skills", sqlite=sqlite)
    tools = ToolRegistry(tmp_path, memory=memory, skill_store=skills)
    dispatcher = Dispatcher(tools, get_logger("test-autonomy"), sqlite=sqlite)
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=memory,
        dispatcher=dispatcher,
        skill_store=skills,
        logger=get_logger("test-autonomy"),
    )
    goal = engine._select_goal()
    goal.evidence = [
        {"checks_ok": True, "learning_ok": 1, "executed": 1, "code_changed": False},
        {"checks_ok": True, "learning_ok": 1, "executed": 1, "code_changed": False},
    ]

    reflection = engine._reflect_on_past(goal)

    assert "code actually changed: 0/2" in reflection
    assert "ZERO code changes" in reflection
    assert any("verifiable project change" in action for action in goal.next_actions)


def test_autonomy_snapshot_detects_frontend_and_root_files(tmp_path: Path):
    engine = AutonomyEngine(
        data_dir=tmp_path / "data",
        memory=None,
        dispatcher=None,
        skill_store=None,
        logger=get_logger("test-autonomy"),
    )
    frontend_file = tmp_path / "frontend" / "src" / "App.tsx"
    frontend_file.parent.mkdir(parents=True)
    frontend_file.write_text("export function App() { return null; }\n")
    root_file = tmp_path / "package.json"
    root_file.write_text('{"scripts":{}}\n')

    before = engine._snapshot_project()
    frontend_file.write_text("export function App() { return 'changed'; }\n")
    root_file.write_text('{"scripts":{"test":"pytest"}}\n')
    after = engine._snapshot_project()

    changed = engine._diff_snapshots(before, after)
    assert "frontend/src/App.tsx" in changed
    assert "package.json" in changed
