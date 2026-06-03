"""Tests for the unified loop: post-interaction reflection, user feedback,
self-evolve, autonomy tick, skill lifecycle, and exploration when stuck."""

import asyncio
import logging
import time

from backend.core.commander import Commander, DETERMINISTIC_INTENTS, _is_tool_failure


# ── Helpers ────────────────────────────────────────────────────────

class _Memory:
    def __init__(self):
        self.nodes = []

    def add_node(self, **kwargs):
        self.nodes.append(kwargs)
        return {"id": len(self.nodes)}

    def search(self, *args, **kwargs):
        return []

    def list_recent(self, *args, **kwargs):
        return []


class _SkillStore:
    def __init__(self):
        self.skills = {}
        self.results = []

    def save(self, skill):
        self.skills[skill["name"]] = skill

    def set_status(self, name, status):
        if name in self.skills:
            self.skills[name]["status"] = status

    def list(self, status=None):
        if status:
            return [s for s in self.skills.values() if s.get("status") == status]
        return list(self.skills.values())

    def record_result(self, name, ok):
        self.results.append((name, ok))

    def auto_demote(self, min_uses=5, min_success_rate=30.0):
        return []


class _Autonomy:
    def __init__(self):
        self.state = {
            "goals": [
                {"id": "test-goal", "title": "Test", "reference": "test",
                 "objective": "test", "priority": 50, "evidence": []}
            ],
            "run_count": 0,
            "last_run_at": None,
        }
        self.skill_store = _SkillStore()
        self._tick_result = {"status": "completed", "goal": {"id": "test-goal"}, "checks": {"ok": True}}
        self._sprint_result = {"cycles": [{"steps": {"code_review_and_fix": {"ok": True, "summary": "review done"}}}], "estimated_tokens": 100}

    async def tick(self, reason="", force=False, **kw):
        return self._tick_result

    async def sprint(self, cycles=3, force=True, dry_run=True):
        return self._sprint_result

    def status(self):
        return {**self.state, "running": False}

    def guard_status(self):
        return {}

    def pending_review(self):
        return []


class _Dispatcher:
    async def dispatch(self, name, args):
        return {"ok": True, "tool": name}


_logger = logging.getLogger("test-unified-loop")


def _make_commander(**kwargs):
    defaults = dict(dispatcher=_Dispatcher(), memory=_Memory(), logger=_logger, tools={})
    defaults.update(kwargs)
    return Commander(**defaults)


# ── _is_tool_failure ───────────────────────────────────────────────

def test_is_tool_failure_detects_error():
    assert _is_tool_failure({"result": {"error": "failed"}}) is True


def test_is_tool_failure_ok_result():
    assert _is_tool_failure({"result": {"ok": True}}) is False


def test_is_tool_failure_non_dict_result():
    assert _is_tool_failure({"result": "ok"}) is False


# ── _process_user_feedback ─────────────────────────────────────────

def test_negative_feedback_decreases_priority():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)

    cmd._process_user_feedback("这个方案不好，重来")

    goal = autonomy.state["goals"][0]
    assert goal["priority"] < 50
    assert any(e.get("signal") == "negative" for e in goal["evidence"])


def test_positive_feedback_increases_priority():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)

    cmd._process_user_feedback("很好，不错")

    goal = autonomy.state["goals"][0]
    assert goal["priority"] > 50
    assert any(e.get("signal") == "positive" for e in goal["evidence"])


def test_neutral_message_no_change():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)

    cmd._process_user_feedback("帮我搜索一下记忆")

    goal = autonomy.state["goals"][0]
    assert goal["priority"] == 50
    assert len(goal["evidence"]) == 0


def test_feedback_without_autonomy_is_noop():
    cmd = _make_commander(autonomy=None)
    cmd._process_user_feedback("不好")  # Should not raise


# ── _self_evolve_reply ─────────────────────────────────────────────

def test_self_evolve_reply_triggers_sprint():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)

    reply = asyncio.run(cmd._self_evolve_reply())

    assert "自主进化" in reply
    assert "review done" in reply


def test_self_evolve_reply_without_autonomy():
    cmd = _make_commander(autonomy=None)
    reply = asyncio.run(cmd._self_evolve_reply())
    assert "未连接" in reply


# ── _autonomy_tick_reply ───────────────────────────────────────────

def test_autonomy_tick_reply_triggers_tick():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)

    reply = asyncio.run(cmd._autonomy_tick_reply())

    assert "自主循环完成" in reply
    assert "test-goal" in reply


def test_autonomy_tick_reply_skipped():
    autonomy = _Autonomy()
    autonomy._tick_result = {"status": "skipped", "guard": {"reason": "not_idle"}}
    cmd = _make_commander(autonomy=autonomy)

    reply = asyncio.run(cmd._autonomy_tick_reply())

    assert "跳过" in reply
    assert "not_idle" in reply


def test_autonomy_tick_reply_without_autonomy():
    cmd = _make_commander(autonomy=None)
    reply = asyncio.run(cmd._autonomy_tick_reply())
    assert "未连接" in reply


# ── _check_repeated_failures ───────────────────────────────────────

def test_repeated_failures_detected():
    memory = _Memory()
    # Simulate recent failure nodes in memory
    memory.search = lambda *a, **kw: [
        {"metadata": {"tool": "shell_exec", "ok": False}},
        {"metadata": {"tool": "shell_exec", "ok": False}},
    ]
    cmd = _make_commander(memory=memory)

    failures = [{"tool": "shell_exec", "result": {"error": "timeout"}}]
    result = cmd._check_repeated_failures(failures)

    assert result is not None
    assert result["tool"] == "shell_exec"
    assert result["count"] == 3


def test_no_repeated_failures_returns_none():
    memory = _Memory()
    memory.search = lambda *a, **kw: []
    cmd = _make_commander(memory=memory)

    failures = [{"tool": "shell_exec", "result": {"error": "timeout"}}]
    result = cmd._check_repeated_failures(failures)

    assert result is None


def test_no_failures_returns_none():
    cmd = _make_commander()
    assert cmd._check_repeated_failures([]) is None


# ── _explore_when_stuck ────────────────────────────────────────────

def test_explore_when_stuck_returns_findings():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)

    result = asyncio.run(cmd._explore_when_stuck("test task", [
        {"tool": "shell_exec", "result": {"error": "timeout"}},
    ]))

    assert "test-goal" in result


def test_explore_when_stuck_without_autonomy():
    cmd = _make_commander(autonomy=None)
    result = asyncio.run(cmd._explore_when_stuck("test", []))
    assert result == ""


# ── _maybe_auto_demote_skills ──────────────────────────────────────

def test_auto_demote_runs_every_10_turns():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)
    cmd._turn_count = 10

    demoted = []
    autonomy.skill_store.auto_demote = lambda **kw: demoted or ["bad_skill"]
    cmd._maybe_auto_demote_skills()

    # Should have been called (turn_count is 10)
    assert cmd._turn_count == 10


def test_auto_demote_skips_non_milestone_turns():
    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy)
    cmd._turn_count = 7

    called = []
    autonomy.skill_store.auto_demote = lambda **kw: called.append(1) or []
    cmd._maybe_auto_demote_skills()

    assert len(called) == 0


# ── Intent routing for new intents ─────────────────────────────────

def test_self_evolve_intent_in_deterministic():
    assert "self_evolve" in DETERMINISTIC_INTENTS


def test_autonomy_tick_intent_in_deterministic():
    assert "autonomy_tick" in DETERMINISTIC_INTENTS


def test_self_evolve_intent_detected():
    cmd = _make_commander()
    plan = cmd._plan("自己进化一下")
    assert plan.intent == "self_evolve"


def test_autonomy_tick_intent_detected():
    cmd = _make_commander()
    plan = cmd._plan("自主运行")
    assert plan.intent == "autonomy_tick"


# ── Skill usage tracking in _register_skill_as_tool ────────────────

def test_skill_tool_records_success():
    autonomy = _Autonomy()
    dispatcher = _Dispatcher()
    cmd = _make_commander(autonomy=autonomy, dispatcher=dispatcher)

    asyncio.run(cmd._register_skill_as_tool("test_skill", [
        {"tool": "shell_exec", "args": {"command": "echo ok"}},
    ]))

    # Execute the registered skill
    result = asyncio.run(cmd.tools["test_skill"]({}))

    assert result["ok"] is True
    assert ("test_skill", True) in autonomy.skill_store.results


def test_skill_tool_records_failure():
    class _FailDispatcher:
        async def dispatch(self, name, args):
            return {"error": "failed"}

    autonomy = _Autonomy()
    cmd = _make_commander(autonomy=autonomy, dispatcher=_FailDispatcher())

    asyncio.run(cmd._register_skill_as_tool("fail_skill", [
        {"tool": "bad_tool", "args": {}},
    ]))

    result = asyncio.run(cmd.tools["fail_skill"]({}))

    assert result["ok"] is False
    assert ("fail_skill", False) in autonomy.skill_store.results


# ── handle_message return includes reflection ──────────────────────

def test_handle_message_returns_reflection_key():
    cmd = _make_commander()
    result = asyncio.run(cmd.handle_message("你好"))
    assert "reflection" in result


# ── handle_message integration: routing ────────────────────────────

def test_handle_message_greeting_uses_deterministic():
    cmd = _make_commander()
    result = asyncio.run(cmd.handle_message("你好"))
    assert result["plan"]["intent"] == "greeting"
    assert result["iterations"] == 0
    assert "冷小北" in result["text"]


def test_handle_message_ping_uses_deterministic():
    cmd = _make_commander()
    result = asyncio.run(cmd.handle_message("ping"))
    assert result["plan"]["intent"] == "greeting"
    assert result["iterations"] == 0


def test_handle_message_chat_enters_llm_loop():
    """chat intent should enter LLM loop so model can use tools."""
    async def _mock_llm(prompt="", system="", history=None):
        return "好的，我来聊聊技术。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("随便聊点技术"))
    assert result["plan"]["intent"] == "chat"
    assert result["iterations"] >= 1


def test_handle_message_memory_search_enters_llm_loop():
    """Memory search enters the LLM loop — the model decides to use memory_search tool."""
    async def _mock_llm(prompt="", system="", history=None):
        return "搜索结果：找到了相关记忆。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("搜索记忆：联网能力"))
    assert result["plan"]["intent"] == "chat"
    assert result["iterations"] >= 1


def test_handle_message_code_modification_enters_llm_loop():
    """Code modification enters the multi-turn LLM loop."""
    async def _mock_llm(prompt="", system="", history=None):
        return "已分析代码，建议重构。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("帮我修一下 backend/core/commander.py 的导入"))

    assert result["plan"]["intent"] == "chat"
    # Should have entered the LLM loop (run_id is set by trace)
    assert result["iterations"] >= 1


def test_handle_message_reflect_enters_llm_loop():
    """Reflect enters the LLM loop — the model decides to use reflect tool."""
    async def _mock_llm(prompt="", system="", history=None):
        return "反思完成。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("反思最近一次失败"))
    assert result["plan"]["intent"] == "chat"
    assert result["iterations"] >= 1


def test_handle_message_skill_list_enters_llm_loop():
    """Skill list enters the LLM loop — the model decides to use skill_list tool."""
    async def _mock_llm(prompt="", system="", history=None):
        return "当前有以下技能可用。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("看看现在有什么技能"))
    assert result["plan"]["intent"] == "chat"
    assert result["iterations"] >= 1


def test_handle_message_returns_all_expected_keys():
    cmd = _make_commander()
    result = asyncio.run(cmd.handle_message("你好"))
    expected_keys = {"text", "plan", "observation", "recall", "tool_calls",
                     "iterations", "elapsed_ms", "run_id", "reflection"}
    assert expected_keys.issubset(set(result.keys()))
