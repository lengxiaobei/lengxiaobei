"""Tests for the unified loop: failure reflection, trigger removal, and routing."""

import asyncio
import logging

from backend.core.commander import Commander, DETERMINISTIC_INTENTS, _is_tool_failure
from backend.core.turn_result import EMPTY_ASSISTANT_REPLY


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


# ── Post-interaction reflection ────────────────────────────────────

def test_post_interaction_reflection_does_not_call_llm_or_create_skill():
    llm_called = {"count": 0}

    async def _unexpected_llm(prompt="", system="", history=None):
        llm_called["count"] += 1
        return '{"should_create_skill": true, "skill_name": "AI", "skill_steps": [{"tool": "web_search", "args": {}}]}'

    cmd = _make_commander(llm_completer=_unexpected_llm)
    plan = type("Plan", (), {"intent": "chat"})()

    result = asyncio.run(cmd._post_interaction_reflect(
        "查一下今天最新 AI 资讯",
        "我查到了几条结果。",
        plan,
        [
            {"tool": "web_search", "result": {"ok": True}},
            {"tool": "web_fetch", "result": {"ok": True}},
            {"tool": "web_fetch", "result": {"ok": True}},
        ],
        [],
    ))

    assert result["skipped"] is True
    assert "no automatic skill generation" in result["reason"]
    assert llm_called["count"] == 0


def test_post_interaction_repeated_failure_does_not_register_dynamic_skill():
    memory = _Memory()
    memory.search = lambda *a, **kw: [
        {"metadata": {"tool": "shell_exec", "ok": False}},
        {"metadata": {"tool": "shell_exec", "ok": False}},
    ]
    cmd = _make_commander(memory=memory)
    plan = type("Plan", (), {"intent": "chat"})()

    result = asyncio.run(cmd._post_interaction_reflect(
        "跑一下命令",
        "命令失败。",
        plan,
        [{"tool": "shell_exec", "result": {"error": "timeout"}}],
        [],
    ))

    assert result["skipped"] is True
    assert "no automatic skill generation" in result["reason"]
    assert "fix_shell_exec_failure" not in cmd.tools


# ── Legacy autonomy trigger words stay out of product intents ──────

def test_self_evolve_intent_is_not_product_facing():
    cmd = _make_commander()
    plan = cmd._plan("自己进化一下")
    assert "self_evolve" not in DETERMINISTIC_INTENTS
    assert plan.intent != "self_evolve"


def test_autonomy_tick_intent_is_not_product_facing():
    cmd = _make_commander()
    plan = cmd._plan("自主运行")
    assert "autonomy_tick" not in DETERMINISTIC_INTENTS
    assert plan.intent != "autonomy_tick"


# ── handle_message return includes reflection ──────────────────────

def test_handle_message_returns_reflection_key():
    async def _mock_llm(prompt="", system="", history=None):
        return "在。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("你好", include_debug=True))
    assert "reflection" in result


# ── handle_message integration: routing ────────────────────────────

def test_handle_message_greeting_enters_llm_loop():
    async def _mock_llm(prompt="", system="", history=None):
        return "在，我听着。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("你好", include_debug=True))
    assert result["plan"]["intent"] == "chat"
    assert result["iterations"] >= 1
    assert "我听着" in result["text"]


def test_handle_message_ping_enters_llm_loop():
    async def _mock_llm(prompt="", system="", history=None):
        return "pong"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("ping", include_debug=True))
    assert result["plan"]["intent"] == "chat"
    assert result["iterations"] >= 1
    assert result["text"] == "pong"


def test_handle_message_empty_llm_reply_is_actionable():
    async def _mock_llm(prompt="", system="", history=None):
        return ""

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("你好", include_debug=True))

    assert result["plan"]["intent"] == "chat"
    assert result["text"] == EMPTY_ASSISTANT_REPLY
    assert "模型返回了空内容" not in result["text"]
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None


def test_handle_message_chat_uses_direct_text_turn():
    seen = {"systems": [], "histories": []}

    async def _mock_llm(prompt="", system="", history=None):
        seen["systems"].append(system)
        seen["histories"].append([dict(item) for item in history])
        return "好的，我来聊聊技术。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("随便聊点技术", include_debug=True))
    assert result["plan"]["intent"] == "chat"
    assert result["iterations"] == 1
    assert "工具调用格式" not in seen["systems"][0]
    assert "当前阶段" not in seen["systems"][0]
    assert seen["histories"][0][0]["role"] == "user"
    assert seen["histories"][0][0]["content"] == "随便聊点技术"
    assert seen["histories"][0][1]["role"] == "user"
    assert "只回答上一句" in seen["histories"][0][1]["content"]
    assert "要点明一个具体偏差" in seen["histories"][0][1]["content"]
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None


def test_handle_message_greeting_does_not_surface_task_metadata():
    async def _mock_llm(prompt="", system="", history=None):
        return "在。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("你好", include_debug=True))

    assert result["plan"]["intent"] == "chat"
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None


def test_handle_message_memory_metadata_keeps_tool_summary_not_raw_calls():
    async def _mock_llm(prompt="", system="", history=None):
        return "在。"

    memory = _Memory()
    cmd = _make_commander(memory=memory, llm_completer=_mock_llm)
    asyncio.run(cmd.handle_message("你好"))

    assistant_node = memory.nodes[-1]
    meta = assistant_node["metadata"]
    assert meta["role"] == "assistant"
    assert meta["tool_call_count"] == 0
    assert meta["task_run_id"]
    assert "tool_calls" not in meta


def test_handle_message_reply_quality_feedback_stays_plain():
    async def _mock_llm(prompt="", system="", history=None):
        return "你说得对，这个回复是答偏了。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("回复全都驴唇不对马嘴", include_debug=True))

    assert result["plan"]["intent"] == "chat"
    assert "答偏" in result["text"]
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None


def test_plain_reply_quality_feedback_blocks_tool_calls_even_if_model_tries():
    calls = {"count": 0}

    async def _mock_llm(prompt="", system="", history=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return (
                "我先查一下天气。\n"
                '<tool name="shell_readonly">{"command":"curl wttr.in/Beijing"}</tool>'
            )
        return "刚才的问题是：我把你对回复质量的反馈误当成了外部查询。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("看看你这回复哪里不对", include_debug=True))

    assert calls["count"] == 2
    assert result["plan"]["intent"] == "chat"
    assert "误当成了外部查询" in result["text"]
    assert result["tool_calls"] == []
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None


def test_handle_message_memory_search_enters_llm_loop():
    """Memory search enters the LLM loop — the model decides to use memory_search tool."""
    async def _mock_llm(prompt="", system="", history=None):
        return "搜索结果：找到了相关记忆。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("搜索记忆：联网能力", include_debug=True))
    assert result["plan"]["intent"] == "general_task"
    assert result["iterations"] >= 1


def test_handle_message_code_modification_routes_to_code_engineer():
    """Code modification uses the deterministic code_engineer entrypoint."""
    async def _mock_llm(prompt="", system="", history=None):
        return "已分析代码，建议重构。"

    class _CodeDispatcher:
        async def dispatch(self, name, args):
            assert name == "code_engineer"
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "files_changed": ["backend/core/commander.py"],
                    "verification": {"ok": True, "checks": []},
                },
            }

    cmd = _make_commander(dispatcher=_CodeDispatcher(), llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("帮我修一下 backend/core/commander.py 的导入", include_debug=True))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "completed"


def test_handle_message_reflect_is_not_a_special_internal_tool_route():
    """Reflection wording stays ordinary user text; no reflect tool is exposed."""
    async def _mock_llm(prompt="", system="", history=None):
        return "反思完成。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("反思最近一次失败", include_debug=True))
    assert result["plan"]["intent"] == "general_task"
    assert result["iterations"] >= 1


def test_handle_message_skill_list_is_not_a_special_internal_tool_route():
    """Skill wording stays ordinary user text; no skill tools are exposed."""
    async def _mock_llm(prompt="", system="", history=None):
        return "当前有以下技能可用。"

    cmd = _make_commander(llm_completer=_mock_llm)
    result = asyncio.run(cmd.handle_message("看看现在有什么技能", include_debug=True))
    assert result["plan"]["intent"] == "general_task"
    assert result["iterations"] >= 1


def test_handle_message_returns_all_expected_keys():
    cmd = _make_commander()
    result = asyncio.run(cmd.handle_message("你好", include_debug=True))
    expected_keys = {"text", "plan", "observation", "recall", "tool_calls",
                     "iterations", "elapsed_ms", "run_id", "reflection"}
    assert expected_keys.issubset(set(result.keys()))


def test_handle_message_default_result_hides_debug_fields():
    cmd = _make_commander()
    result = asyncio.run(cmd.handle_message("你好"))

    assert "run_id" not in result
    assert "plan" not in result
    assert "tool_calls" not in result
    assert "iterations" not in result
    assert "elapsed_ms" not in result
    assert {"text", "task_run", "inline_answer"}.issubset(result.keys())
