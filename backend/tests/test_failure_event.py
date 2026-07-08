from __future__ import annotations

import pytest

from backend.autonomy.failure_event import (
    FailureEventJournal,
    FailureTaskOutcome,
    FailureTaskOutcomeJournal,
    classify_failure_event,
    classify_failure_source,
    failure_class_from_task_error,
    failure_ids_from_task_error,
    linked_failure_count_from_task_error,
    make_failure_event,
    resolution_status_for_action,
    summarize_failure_learning,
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


def test_failure_task_helpers_parse_class_and_resolution_status():
    message = "no_tool_call:backend/core/commander.py\nfailure_ids=fail_1,fail_2\nlinked_failure_count=2"
    assert failure_class_from_task_error(message) == "no_tool_call"
    assert failure_ids_from_task_error(message) == ["fail_1", "fail_2"]
    assert linked_failure_count_from_task_error(message) == 2
    assert failure_class_from_task_error("") == "unknown"
    assert resolution_status_for_action("passed") == "verified"
    assert resolution_status_for_action("reverted") == "attempt_failed"
    assert resolution_status_for_action("quarantined") == "stalled"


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

    recent = journal.recent(limit=1)
    assert [item.id for item in recent] == [second.id]
    assert recent[0].source == "didnt_act"
    assert first.id != second.id


def test_failure_task_outcome_journal_appends_jsonl(tmp_path):
    journal = FailureTaskOutcomeJournal(tmp_path / "failure_task_outcomes.jsonl")

    outcome = journal.append(
        task_id="task-1",
        failure_class="no_tool_call",
        failure_ids=["fail_1", "fail_2"],
        linked_failure_count=2,
        action="passed",
        target_file="backend/core/commander.py",
        verifiable_by="pytest backend/tests/test_unfulfilled_intent_guard.py -q",
        test_status="passed",
        detail="awaiting review",
        branch="lengxb/autonomy/task-1",
        sha="a" * 40,
        elapsed_ms=12.5,
    )

    assert outcome.resolution_status == "verified"
    assert outcome.linked_failure_count == 2
    assert journal.recent(limit=1)[0].task_id == "task-1"
    assert "no_tool_call" in journal.path.read_text(encoding="utf-8")


def test_summarize_failure_learning_detects_regression_after_verified_fix():
    first = make_failure_event(source="didnt_act", assistant_text="我来查", created_at=100.0)
    recurring = make_failure_event(source="didnt_act", assistant_text="我来搜", created_at=300.0)
    outcome = FailureTaskOutcome(
        task_id="task-1",
        failure_class="no_tool_call",
        failure_ids=[first.id],
        linked_failure_count=1,
        resolution_status="verified",
        action="passed",
        target_file="backend/core/commander.py",
        verifiable_by="pytest backend/tests/test_unfulfilled_intent_guard.py -q",
        test_status="passed",
        detail="awaiting review",
        branch="branch",
        sha="a" * 40,
        elapsed_ms=10.0,
        created_at=200.0,
    )

    summary = summarize_failure_learning([first, recurring], [outcome])
    item = summary["classes"][0]

    assert item["failure_class"] == "no_tool_call"
    assert item["status"] == "regressed"
    assert item["recurrence_count"] == 1
    assert item["recurring_failure_ids"] == [recurring.id]
    assert item["covered_failure_ids"] == [first.id]
