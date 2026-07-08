"""Public turn-result boundary tests."""

from __future__ import annotations

from backend.core.turn_result import EMPTY_ASSISTANT_REPLY, public_turn_result


def test_public_turn_result_keeps_plain_chat_plain() -> None:
    result = public_turn_result({
        "text": "在，我听着。",
        "plan": {"intent": "chat", "tool": None},
        "task_contract": None,
        "task_assessment": None,
        "task_run": None,
        "iterations": 1,
        "skill_hits": ["weather"],
    })

    assert result["text"] == "在，我听着。"
    assert result["task_run"] is None
    assert "plan" not in result
    assert "task_contract" not in result
    assert "task_assessment" not in result
    assert "tool_calls" not in result
    assert "skill_hits" not in result


def test_public_turn_result_exposes_only_task_run_for_foreground_work() -> None:
    result = public_turn_result({
        "text": "读完了",
        "plan": {"intent": "local_file_read", "tool": "filesystem_read"},
        "task_contract": {"kind": "local_work"},
        "task_assessment": {"status": "completed"},
        "task_run": {"status": "completed"},
        "tool_calls": [{"name": "filesystem_read"}],
    })

    assert result["task_run"] == {"status": "completed"}
    assert "plan" not in result
    assert "task_contract" not in result
    assert "task_assessment" not in result
    assert "tool_calls" not in result


def test_public_turn_result_keeps_fast_research_as_inline_answer() -> None:
    result = public_turn_result({
        "text": "挑这 5 条值得关注的 AI 资讯。",
        "inline_answer": True,
        "plan": {"intent": "fast_research", "tool": None},
        "task_contract": {"kind": "research"},
        "task_assessment": {"status": "completed"},
        "task_run": {"kind": "research", "status": "completed"},
        "tool_calls": [
            {
                "name": "web_fetch",
                "args": {"url": "https://example.com/feed.xml"},
                "result": {"ok": True, "result": "<rss>raw feed</rss>"},
            },
        ],
    })

    assert result["text"].startswith("挑这 5 条")
    assert result["task_run"] is None
    assert "plan" not in result
    assert "task_contract" not in result
    assert "task_assessment" not in result
    assert "tool_calls" not in result


def test_public_turn_result_uses_inline_answer_without_plan() -> None:
    result = public_turn_result({
        "text": "挑这 5 条值得关注的 AI 资讯。",
        "inline_answer": True,
        "task_run": {"kind": "research", "status": "completed"},
        "iterations": 0,
    })

    assert result["text"].startswith("挑这 5 条")
    assert result["task_run"] is None
    assert "plan" not in result


def test_public_turn_result_does_not_hide_task_run_from_plan_alone() -> None:
    result = public_turn_result({
        "text": "挑这 5 条值得关注的 AI 资讯。",
        "plan": {"intent": "fast_research", "tool": None},
        "task_run": {"kind": "research", "status": "completed"},
        "iterations": 0,
    })

    assert result["task_run"] == {"kind": "research", "status": "completed"}


def test_public_turn_result_keeps_weather_as_inline_answer() -> None:
    result = public_turn_result({
        "text": "北京现在 22°C，空气不太好。",
        "inline_answer": True,
        "plan": {
            "intent": "general_task",
            "tool": None,
            "args": {"capabilities": ["weather_lookup"]},
        },
        "task_contract": {"kind": "local_work", "capabilities": ["weather_lookup"]},
        "task_assessment": {"status": "completed"},
        "task_run": {"kind": "local_work", "status": "completed"},
        "tool_calls": [{"name": "web_fetch", "args": {"url": "https://wttr.in/Beijing?format=j1"}}],
    })

    assert result["text"].startswith("北京现在")
    assert result["task_run"] is None
    assert "plan" not in result
    assert "task_contract" not in result
    assert "task_assessment" not in result
    assert "tool_calls" not in result


def test_public_turn_result_hides_raw_tool_payloads() -> None:
    raw_feed = "<rss>" + ("raw article body " * 100) + "</rss>"
    raw_html = "<html>" + ("local artifact source " * 100) + "</html>"

    result = public_turn_result({
        "text": "整理好了",
        "tool_calls": [
            {
                "name": "web_fetch",
                "args": {"url": "https://example.com/feed.xml", "timeout": 8},
                "result": {
                    "ok": True,
                    "tool": "web_fetch",
                    "result": raw_feed,
                    "elapsed_ms": 12.3,
                },
            },
            {
                "name": "filesystem_write",
                "args": {"path": "/tmp/demo.html", "content": raw_html},
                "result": {"ok": True, "result": {"path": "/tmp/demo.html"}},
            },
        ],
    })

    assert "tool_calls" not in result
    assert "raw article body " * 20 not in str(result)
    assert "local artifact source " * 20 not in str(result)


def test_public_turn_result_uses_adapter_default_text() -> None:
    result = public_turn_result({})

    assert result["text"] == EMPTY_ASSISTANT_REPLY
    assert "没拿到可用回复" in result["text"]
    assert "不能算完成" in result["text"]
    assert "假装完成" not in result["text"]


def test_empty_assistant_reply_states_blocker_without_handoff() -> None:
    assert "没有返回内容" in EMPTY_ASSISTANT_REPLY
    assert "不能算完成" in EMPTY_ASSISTANT_REPLY
    assert "链路" not in EMPTY_ASSISTANT_REPLY
    assert "可以直接重试" not in EMPTY_ASSISTANT_REPLY
    assert "把目标缩成" not in EMPTY_ASSISTANT_REPLY
