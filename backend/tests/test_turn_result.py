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
    })

    assert result["text"] == "在，我听着。"
    assert result["plan"]["intent"] == "chat"
    assert result["task_contract"] is None
    assert result["task_assessment"] is None
    assert result["task_run"] is None
    assert result["tool_calls"] == []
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
    assert result["tool_calls"] == [{"name": "filesystem_read"}]
    assert task_metadata_is_hidden(result) is False


def test_public_turn_result_uses_adapter_default_text() -> None:
    result = public_turn_result({})

    assert result["text"] == EMPTY_ASSISTANT_REPLY
    assert "没拿到可用回复" in result["text"]
    assert "这轮" not in result["text"]
    assert "假装完成" not in result["text"]
