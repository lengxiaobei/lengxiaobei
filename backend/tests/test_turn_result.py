"""Public turn-result boundary tests."""

from __future__ import annotations

from backend.core.turn_result import (
    EMPTY_ASSISTANT_REPLY,
    public_turn_result,
    task_metadata_is_hidden,
)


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
    assert result["plan"]["intent"] == "chat"
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None
    assert result["tool_calls"] == []
    assert "skill_hits" not in result
    assert task_metadata_is_hidden(result) is True


def test_public_turn_result_preserves_foreground_task_metadata() -> None:
    result = public_turn_result({
        "text": "读完了",
        "plan": {"intent": "local_file_read", "tool": "filesystem_read"},
        "task_contract": {"kind": "local_work"},
        "task_assessment": {"status": "completed"},
        "task_run": {"status": "completed"},
        "tool_calls": [{"name": "filesystem_read"}],
    })

    assert result["task_contract"] == {"kind": "local_work"}
    assert result["task_assessment"] == {"status": "completed"}
    assert result["task_run"] == {"status": "completed"}
    assert result["tool_calls"] == [{"name": "filesystem_read", "args": {}}]
    assert task_metadata_is_hidden(result) is False


def test_public_turn_result_keeps_fast_research_as_inline_answer() -> None:
    result = public_turn_result({
        "text": "挑这 5 条值得关注的 AI 资讯。",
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
    assert result["plan"]["intent"] == "fast_research"
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None
    assert result["tool_calls"] == []
    assert task_metadata_is_hidden(result) is True


def test_public_turn_result_keeps_weather_as_inline_answer() -> None:
    result = public_turn_result({
        "text": "北京现在 22°C，空气不太好。",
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
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None
    assert result["tool_calls"] == []
    assert task_metadata_is_hidden(result) is True


def test_public_turn_result_compacts_raw_tool_payloads() -> None:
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

    calls = result["tool_calls"]
    assert calls[0]["args"] == {"url": "https://example.com/feed.xml", "timeout": 8}
    assert calls[0]["result"]["ok"] is True
    assert calls[0]["result"]["tool"] == "web_fetch"
    assert calls[0]["result"]["preview"].startswith("<rss>raw article body")
    assert len(calls[0]["result"]["preview"]) <= 240
    assert "raw article body " * 20 not in str(calls)
    assert calls[1]["args"]["path"] == "/tmp/demo.html"
    assert len(calls[1]["args"]["content"]) <= 240
    assert "local artifact source " * 20 not in str(calls)
    assert calls[1]["result"]["preview"] == "/tmp/demo.html"


def test_public_turn_result_uses_adapter_default_text() -> None:
    result = public_turn_result({})

    assert result["text"] == EMPTY_ASSISTANT_REPLY
    assert "没拿到可用回复" in result["text"]
    assert "这轮" not in result["text"]
    assert "假装完成" not in result["text"]
