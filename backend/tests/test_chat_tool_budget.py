"""Tests for the per-turn tool-call budget and stuck-detection in the
agent loop.

These guard the failure mode the user hit in production: 20 tool calls,
no final reply, fallback text "我执行了诊断工具，但模型最终回复为空"
that hid the real problem.  The fix is in three places:

  * ``AgentConfig`` exposes ``max_tool_calls_per_turn`` and
    ``synthesize_nudge_threshold``.
  * ``RunState.check_stuck`` now also counts cumulative calls across
    the whole turn (catches "6 list_files spread across rounds" that
    the recency window alone missed).
  * ``Commander._fallback_reply_from_tool_observations`` accepts a
    ``reason`` so the caller can explain WHY the model didn't answer.
"""

from __future__ import annotations

from backend.core.agent_types import AgentConfig, RunState
from backend.core.commander import Commander
from backend.core import response_formatting as reply_formatter
from backend.core.response_formatting import format_llm_failure_reply


# ── config defaults ────────────────────────────────────────────


def test_config_has_per_turn_tool_cap():
    cfg = AgentConfig()
    # Must exist and be tight enough to actually fire during a chat
    # turn.  12 = a few diagnostic probes + a few targeted reads; a
    # turn that needs more is by definition looping.
    assert hasattr(cfg, "max_tool_calls_per_turn")
    assert cfg.max_tool_calls_per_turn <= 12
    assert cfg.synthesize_nudge_threshold < cfg.max_tool_calls_per_turn


# ── RunState.check_stuck ───────────────────────────────────────


def _history(*entries):
    """Build a tool_call_history from (name, args, ok) triples."""
    state = RunState()
    for name, args, ok in entries:
        state.record_tool_call(name, args, ok)
    return state


def test_check_stuck_returns_none_under_threshold():
    state = _history(
        ("list_files", {"p": "a"}, True),
        ("list_files", {"p": "b"}, True),
    )
    assert state.check_stuck() is None


def test_check_stuck_recency_4x_same_tool():
    """4 same-tool calls in the last 5 still fires."""
    state = _history(
        ("shell_readonly", {"cmd": "x"}, True),
        ("shell_readonly", {"cmd": "y"}, True),
        ("shell_readonly", {"cmd": "z"}, True),
        ("shell_readonly", {"cmd": "w"}, True),
    )
    msg = state.check_stuck()
    assert msg is not None
    assert "shell_readonly" in msg


def test_check_stuck_cumulative_six_calls_of_same_tool():
    """Regression: recency window missed this.  6 total calls of one
    tool — even if spread across rounds — should warn.  We alternate
    with a different tool so the LAST 5 window has only 3 of the
    target tool, which is below the recency threshold (4) — only the
    cumulative rule can fire here."""
    calls = []
    for i in range(6):
        calls.append(("filesystem_read", {"p": f"f{i}"}, True))
        calls.append(("list_files", {"p": f"d{i}"}, True))
    state = _history(*calls)
    msg = state.check_stuck()
    assert msg is not None
    assert "filesystem_read" in msg
    # Must mention the cumulative count, not just the recency.
    assert "累计" in msg or "本轮" in msg


def test_check_stuck_does_not_fire_for_diverse_tools_under_cap():
    """10 different tools used 1× each is a healthy diagnostic sweep,
    not a stuck loop.  The recency rule and the cumulative rule must
    both stay quiet."""
    state = _history(
        *[(f"tool_{i}", {"i": i}, True) for i in range(10)]
    )
    assert state.check_stuck() is None


def test_check_stuck_failed_repeats_still_fire():
    """3 failed calls of the same tool → exact-repeat warning."""
    state = _history(
        ("shell_readonly", {"cmd": "x"}, False),
        ("shell_readonly", {"cmd": "x"}, False),
        ("shell_readonly", {"cmd": "x"}, False),
    )
    msg = state.check_stuck()
    assert msg is not None
    assert "shell_readonly" in msg
    assert "失败" in msg


# ── _fallback_reply_from_tool_observations ────────────────────


def _fake_commander():
    """Build a minimal Commander instance without going through __init__
    so we can call the pure helper directly.  The method only reads
    ``observations`` so no other state is needed."""
    return Commander.__new__(Commander)


def test_fallback_includes_reason_when_provided():
    cmdr = _fake_commander()
    obs = [
        {"tool": "list_files", "args": {"p": "."}, "result": {"ok": True, "files": ["a.py"]}},
    ]
    out = cmdr._fallback_reply_from_tool_observations(
        obs,
        reason="我已经连续执行了 13 步（上限 12），继续重复不划算；先把可确认的结果给你：",
    )
    assert "连续执行了 13 步" in out
    assert "可确认的结果" in out
    assert "文件结果" in out
    assert "a.py" in out
    assert "list_files" not in out
    assert "工具调用" not in out
    assert "模型" not in out
    assert "最简摘要" not in out
    # Should NOT contain the old misleading "诊断工具" phrasing.
    assert "诊断工具" not in out


def test_fallback_default_reason_is_honest():
    cmdr = _fake_commander()
    obs = [
        {"tool": "filesystem_read", "args": {"p": "x"}, "result": {"ok": True}},
    ]
    out = cmdr._fallback_reply_from_tool_observations(obs)
    assert out
    # Default path explains the situation instead of pretending the
    # model was being helpful.
    assert "能确认的部分" in out
    assert "没拿到模型总结" not in out
    assert "工具调用" not in out
    assert "模型" not in out
    assert "继续追问" not in out
    assert "换个更具体的问法" not in out
    assert "文件结果" in out
    assert "filesystem_read" not in out


def test_fallback_reason_avoids_model_scaffold_terms():
    cmdr = _fake_commander()
    obs = [
        {"tool": "list_files", "args": {"p": "."}, "result": {"ok": True, "files": ["a.py"]}},
    ]
    out = cmdr._fallback_reply_from_tool_observations(obs)

    assert "模型未生成" not in out
    assert "最简摘要" not in out
    assert "没拿到模型总结" not in out
    assert "工具调用" not in out
    assert "能确认" in out


def test_fallback_empty_observations_returns_empty_string():
    """If the model never called a tool, the caller decides what to say —
    we don't fabricate a summary."""
    cmdr = _fake_commander()
    assert cmdr._fallback_reply_from_tool_observations([]) == ""


def test_fallback_handles_shell_result_shape():
    cmdr = _fake_commander()
    obs = [
        {
            "tool": "shell_readonly",
            "args": {"cmd": "ls"},
            "result": {"returncode": 0, "stdout": "a.py\nb.py", "stderr": ""},
        },
    ]
    out = cmdr._fallback_reply_from_tool_observations(obs, reason="原因：测试")
    assert "命令输出" in out
    assert "returncode=0" not in out
    assert "shell_readonly" not in out
    assert "a.py" in out


def test_fallback_unwraps_nested_tool_result_shape():
    cmdr = _fake_commander()
    obs = [
        {
            "tool": "shell_readonly",
            "args": {"command": "wc -l backend/core/commander.py"},
            "result": {
                "ok": True,
                "tool": "shell_exec",
                "result": {
                    "returncode": 0,
                    "stdout": "944 backend/core/commander.py\n",
                    "stderr": "",
                },
                "elapsed_ms": 42.0,
            },
        },
    ]

    out = cmdr._fallback_reply_from_tool_observations(obs)

    assert "命令输出" in out
    assert "944 backend/core/commander.py" in out
    assert '"tool": "shell_exec"' not in out
    assert "elapsed_ms" not in out
    assert "returncode" not in out


def test_llm_failure_reply_states_blocker_without_customer_support_copy():
    out = format_llm_failure_reply("auth", "Invalid API Key")

    assert out.startswith("智能服务没接上")
    assert "这轮不能算完成" in out
    assert "卡点" in out
    assert "LLM_API_KEY" in out
    assert "模型这边卡住了" not in out
    assert "当前模型" not in out
    assert "模型认证失败" not in out
    assert "请检查服务商后台" not in out
    assert "可以直接重试" not in out


def test_llm_failure_reply_for_unknown_keeps_blocker_short():
    out = format_llm_failure_reply(
        "unknown",
        "LLM router error: all providers failed: [minimax] Server error for https://api.example.test",
    )

    assert out.startswith("智能服务没接上")
    assert "没有拿到可用结果" in out
    assert "minimax" not in out.lower()
    assert "provider" not in out.lower()
    assert "http" not in out.lower()
    assert "LLM router" not in out
    assert "智能服务链路" not in out
    assert "模型这边卡住了" not in out
    assert "当前模型" not in out
    assert "暂时不可用" not in out
    assert "可以直接重试" not in out
    assert "临时切到" not in out


def test_llm_failure_reply_for_server_error_hides_router_details():
    out = format_llm_failure_reply(
        "server_error",
        "all providers failed: [minimax] Server error '529 Unknown Status Code' for url",
    )

    assert out.startswith("智能服务没接上")
    assert "临时故障" in out
    assert "minimax" not in out.lower()
    assert "provider" not in out.lower()
    assert "529" not in out
    assert "没有形成可用结果" in out
    assert "可以直接重试" not in out


def test_llm_failure_reply_avoids_provider_jargon():
    out = format_llm_failure_reply("billing", "quota exhausted")

    assert "卡点" in out
    assert "可用服务配置" in out
    assert "provider" not in out.lower()


def test_synthesizes_web_search_results_for_user():
    cmdr = _fake_commander()
    obs = [
        {
            "tool": "web_search",
            "args": {"query": "今天 AI 资讯"},
            "result": {
                "ok": True,
                "results": (
                    "1. OpenAI 发布新研究 — 关于内容来源标记 | https://openai.com/news\n"
                    "2. Google 更新 Gemini — 多模态能力增强 | https://blog.google/ai\n"
                ),
            },
        },
    ]

    out = reply_formatter.synthesize_answer_from_tool_observations(obs)

    assert "今天 AI 资讯" in out
    assert "OpenAI 发布新研究" in out
    assert "多模态能力增强" in out
    assert "https://blog.google/ai" in out
    assert "链接：" in out
    assert "打开最关键的页面核对细节" in out
    assert "来源：" not in out
    assert "搜索结果摘要" not in out
    assert "正式判断" not in out
    assert "工具调用陷入重复" not in out


def test_guardrail_final_prefers_web_synthesis_over_diagnostics():
    cmdr = _fake_commander()
    obs = [
        {
            "tool": "web_search",
            "args": {"query": "AI 最新资讯"},
            "result": {
                "ok": True,
                "results": "1. Anthropic 发布更新 — 编程能力提升 | https://anthropic.com/news",
            },
        },
    ]

    out = reply_formatter.final_reply_from_observations_or_diagnostic(
        obs,
        "工具调用陷入重复：web_fetch(4次)",
    )

    assert "Anthropic 发布更新" in out
    assert "工具调用陷入重复" not in out


def test_guardrail_final_uses_plain_blocker_when_no_synthesis_available():
    obs = [
        {
            "tool": "shell_readonly",
            "args": {"command": "pwd"},
            "result": {"returncode": 0, "stdout": "/tmp/project\n", "stderr": ""},
        },
    ]

    out = reply_formatter.final_reply_from_observations_or_diagnostic(
        obs,
        "这轮卡在重复动作上，已经停止继续重复。",
    )

    assert "这轮卡在重复动作上" in out
    assert "命令输出" in out
    assert "/tmp/project" in out
    assert "工具调用陷入重复" not in out
    assert "模型未能收敛" not in out
