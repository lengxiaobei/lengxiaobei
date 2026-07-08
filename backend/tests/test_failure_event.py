from __future__ import annotations

import json

import pytest

from backend.core.failure_event import (
    FailureEventJournal,
    classify_failure_event,
    classify_failure_source,
    make_failure_event,
    repair_task_for_failure,
    regression_test_for_failure,
    verification_for_failure_class,
)


def test_classify_failure_source_keeps_didnt_act_distinct():
    assert classify_failure_source("didnt_act") == ("commander", "high")
    assert classify_failure_source("bad_answer") == ("commander", "medium")


def test_unknown_failure_source_is_rejected():
    with pytest.raises(ValueError):
        classify_failure_source("random_noise")


def test_classify_failure_event_maps_no_tool_call():
    event = make_failure_event(
        source="didnt_act",
        user_signal="didnt_act_button",
        assistant_text="我来查一下",
        created_at=123.0,
    )

    classification = classify_failure_event(event)

    assert classification.failure_class == "no_tool_call"
    assert classification.suspected_owner == "backend/core/commander.py"
    assert classification.actionable is True
    assert classification.confidence >= 0.8


def test_classify_failure_event_maps_missing_verification_to_task_assessment():
    event = make_failure_event(
        source="verification_missing",
        user_signal=(
            "auto_task_failure status=completed_unverified; objective=把这个保存成文件; "
            "reason=还没有完成可确认的检查。"
        ),
        assistant_text="保存好了",
    )

    classification = classify_failure_event(event)
    command = verification_for_failure_class(classification.failure_class)

    assert classification.failure_class == "execution_stalled"
    assert classification.suspected_owner == "backend/core/task_assessment.py"
    assert classification.confidence >= 0.8
    assert "test_task_assessment.py" in command


def test_classify_failure_event_maps_turn_exception_to_commander_boundary():
    event = make_failure_event(
        source="turn_exception",
        user_signal="turn_exception; user_goal=帮我打开桌面文档",
        assistant_text="RuntimeError: commander crashed",
    )

    classification = classify_failure_event(event)

    assert classification.failure_class == "execution_stalled"
    assert classification.suspected_owner == "backend/core/commander.py"
    assert classification.actionable is True


def test_classify_failure_event_keeps_cancel_non_actionable():
    event = make_failure_event(source="user_cancel", user_signal="cancel_button")

    classification = classify_failure_event(event)

    assert classification.failure_class == "user_cancel"
    assert classification.actionable is False


def test_classify_failure_event_detects_model_unavailable():
    event = make_failure_event(
        source="bad_answer",
        assistant_text="Provider xiaomi-cn is set but no API key was found: 401",
    )

    classification = classify_failure_event(event)

    assert classification.failure_class == "model_unavailable"
    assert classification.suspected_owner == "backend/core/llm/router.py"
    assert "test_llm_router" in verification_for_failure_class(classification.failure_class)


def test_execution_stalled_verification_uses_product_boundary_tests():
    event = make_failure_event(
        source="bad_answer",
        user_signal="这轮 stalled 了，没有产物",
        assistant_text="任务被标记为 stalled",
    )
    classification = classify_failure_event(event)
    command = verification_for_failure_class(classification.failure_class)

    assert classification.failure_class == "execution_stalled"
    assert classification.suspected_owner == "backend/core/task_assessment.py"
    assert "test_task_assessment.py" in command
    assert "test_conversations_route.py" in command
    assert "test_task_runner.py" not in command
    assert "test_task_source.py" not in command
    assert "test_autonomy_v2_api.py" not in command
    assert "test_autonomy_engine.py" not in command
    assert "test_autonomy_impact.py" not in command


def test_failed_verification_tool_error_points_to_task_assessment():
    event = make_failure_event(
        source="tool_error",
        user_signal=(
            "auto_task_failure status=blocked; objective=帮我做一个番茄钟网页工具; "
            "reason=检查没通过，不能确认任务已经完成"
        ),
        assistant_text="文件已经写入，但读回验证没有通过。",
    )

    classification = classify_failure_event(event)
    command = verification_for_failure_class(classification.failure_class)

    assert classification.failure_class == "execution_stalled"
    assert classification.suspected_owner == "backend/core/task_assessment.py"
    assert classification.confidence >= 0.8
    assert "test_task_assessment.py" in command


def test_ui_misleading_failure_uses_frontend_build_verifier():
    event = make_failure_event(
        source="bad_answer",
        user_signal="按钮显示 soon，没真支持",
        assistant_text="前台动作是占位。",
    )
    classification = classify_failure_event(event)
    command = verification_for_failure_class(classification.failure_class)

    assert classification.failure_class == "ui_misleading"
    assert classification.suspected_owner == "frontend/src/components/Chat/MessageList.tsx"
    assert command == "npm run build --prefix frontend"
    assert event.repair_task["verification_command"] == "npm run build --prefix frontend"


def test_repair_task_for_failure_turns_classification_into_small_fix_task():
    event = make_failure_event(
        source="tool_error",
        user_signal=(
            "auto_task_failure status=blocked; objective=帮我做一个番茄钟网页工具; "
            "reason=检查没通过，不能确认任务已经完成"
        ),
        assistant_text="文件已经写入，但读回验证没有通过。",
    )
    classification = classify_failure_event(event)

    task = repair_task_for_failure(event, classification)

    assert task["target"] == "backend/core/task_assessment.py"
    assert task["title"] == "补上失败任务的最小验证闭环"
    assert "帮我做一个番茄钟网页工具" in task["instruction"]
    assert "补对应回归测试" in task["instruction"]
    assert "test_task_assessment.py" in task["verification_command"]
    assert "task_runner" not in str(task)


def test_repair_task_for_user_cancel_is_empty():
    event = make_failure_event(source="user_cancel", user_signal="cancel_button")
    classification = classify_failure_event(event)

    assert repair_task_for_failure(event, classification) == {}
    assert regression_test_for_failure(classification) == {}


def test_make_failure_event_trims_large_assistant_text():
    event = make_failure_event(
        source="bad_answer",
        session_id="session-1",
        message_id="msg-1",
        user_signal="bad_answer_button",
        assistant_text="x" * 5000,
        created_at=123.0,
    )

    assert event.id.startswith("fail_")
    assert event.source == "bad_answer"
    assert event.suspected_area == "commander"
    assert event.severity == "medium"
    assert event.created_at == 123.0
    assert event.resolved_at is None
    assert len(event.assistant_text) == 4000
    assert event.assistant_text.endswith("…")


def test_make_failure_event_persists_repair_evidence():
    event = make_failure_event(
        source="didnt_act",
        session_id="session-1",
        message_id="a-1",
        user_signal="didnt_act_button; user_goal=帮我打开桌面方案文档",
        assistant_text="我来处理",
        created_at=123.0,
    )

    payload = event.to_dict()

    assert payload["failure_class"] == "no_tool_call"
    assert payload["suspected_owner"] == "backend/core/commander.py"
    assert "test_unfulfilled_intent_guard.py" in payload["verification_command"]
    assert payload["repair_task"]["target"] == "backend/core/commander.py"
    assert "帮我打开桌面方案文档" in payload["repair_task"]["instruction"]
    assert payload["regression_test"]["target"] == "backend/core/commander.py"
    assert payload["regression_test"]["failure_class"] == "no_tool_call"
    assert "test_unfulfilled_intent_guard.py" in payload["regression_test"]["command"]
    assert "不能只承诺不动手" in payload["regression_test"]["assertion"]
    assert payload["actionable"] is True


def test_failure_event_journal_appends_jsonl_and_reads_recent(tmp_path):
    journal = FailureEventJournal(tmp_path / "failure_events.jsonl")

    first = journal.append(
        source="bad_answer",
        session_id="session-1",
        message_id="a-1",
        user_signal="bad_answer_button",
        assistant_text="答非所问",
    )
    second = journal.append(
        source="didnt_act",
        session_id="session-1",
        message_id="a-2",
        user_signal="didnt_act_button",
        assistant_text="我来处理",
    )

    lines = journal.path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    payload = json.loads(lines[-1])
    assert payload["failure_class"] == "no_tool_call"
    assert payload["repair_task"]["target"] == "backend/core/commander.py"
    assert "test_unfulfilled_intent_guard.py" in payload["verification_command"]
    assert payload["regression_test"]["target"] == "backend/core/commander.py"
    assert "test_unfulfilled_intent_guard.py" in payload["regression_test"]["command"]

    recent = journal.recent(limit=1)
    assert [item.id for item in recent] == [second.id]
    assert recent[0].source == "didnt_act"
    assert recent[0].failure_class == "no_tool_call"
    assert recent[0].repair_task["target"] == "backend/core/commander.py"
    assert recent[0].regression_test["failure_class"] == "no_tool_call"
    assert first.id != second.id
