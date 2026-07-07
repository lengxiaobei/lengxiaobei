"""API tests for the MicroTask review lifecycle routes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routes import autonomy_v2
from backend.autonomy.failure_event import FailureEventJournal, FailureTaskOutcomeJournal
from backend.autonomy.microtask import make_microtask
from backend.autonomy.task_runner import (
    AcceptReviewResult,
    BulkDismissReport,
    DeliveryResult,
    RunningReconcileReport,
    ReviewReconcileReport,
    TaskLifecycleError,
    TickStats,
)


class FakeRunner:
    def __init__(self, project_root: Path | None = None) -> None:
        self.project_root = project_root or Path("/tmp/lengxiaobei-autonomy-v2-test")
        self.accepted: list[str] = []
        self.dismissed: list[tuple[str, str]] = []
        self.bulk_payloads: list[dict] = []
        self.review_payloads: list[dict] = []
        self.artifact_payloads: list[dict] = []
        self.reconcile_payloads: list[dict] = []
        self.running_payloads: list[dict] = []
        self.manual_payloads: list[dict] = []
        self.spawned_from: list[str] = []
        self.run_payloads: list[str] = []
        self.split_payloads: list[str] = []
        self.spawned_task = None
        self.stats = TickStats()
        self.store = SimpleNamespace(
            counts=lambda: {"dismissed": 2},
            get=lambda task_id: self.spawned_task if self.spawned_task and self.spawned_task.id == task_id else None,
            list_by_status=lambda statuses, limit=200: [],
            tick_stats=lambda: {
                "total_ticks": 1,
                "productive_ticks": 1,
                "reverted_ticks": 0,
                "quarantined_ticks": 0,
                "no_task_ticks": 0,
                "error_ticks": 0,
                "productive_ratio": 1.0,
                "reverted_ratio": 0.0,
                "by_test_status": {"passed": 1},
            },
            recent_ticks=lambda limit=20: [{"id": "tick-1", "action": "passed"}],
        )
        self.discovery = SimpleNamespace(
            run=lambda: SimpleNamespace(
                discovered=0,
                inserted=0,
                by_source={"failure_event": 0},
                skipped=[{
                    "source_type": "failure_event",
                    "failure_class": "no_tool_call",
                    "status": "stalled",
                    "reason": "requires_split_or_manual_review",
                }],
            )
        )
        self.worktree_manager = SimpleNamespace(
            review_branch_available=lambda branch: branch == "lengxb/autonomy/live"
        )

    def create_manual_task(self, *, goal: str, target_file: str, verifiable_by=None):
        self.manual_payloads.append({
            "goal": goal,
            "target_file": target_file,
            "verifiable_by": verifiable_by,
        })
        task = make_microtask(
            source_type="manual",
            target_file=target_file or "frontend/public/autonomy-demo/index.html",
            verifiable_by=verifiable_by or "python -c pass",
            acceptance="exit_code==0",
            error_message=f"用户任务: {goal}",
        )
        self.spawned_task = task
        return task

    def spawn_next_from_action_plan(self, task_id: str):
        self.spawned_from.append(task_id)
        return self.create_manual_task(
            goal=f"spawned from {task_id}",
            target_file="backend/tests/test_commander_fallback.py",
            verifiable_by="pytest backend/tests/test_commander_fallback.py -q",
        )

    def run_task(self, task_id: str):
        self.run_payloads.append(task_id)
        if self.spawned_task is not None:
            self.spawned_task.status = "pending_review"
            self.spawned_task.branch_name = f"lengxb/autonomy/{task_id}"
            self.spawned_task.last_test_status = "passed"
        return SimpleNamespace(
            task_id=task_id,
            action="passed",
            detail="awaiting human review",
            test_result=SimpleNamespace(status="passed"),
            branch=f"lengxb/autonomy/{task_id}",
            sha="def456",
            elapsed_ms=9.0,
        )

    def split_smaller_task(self, task_id: str):
        self.split_payloads.append(task_id)
        return self.create_manual_task(
            goal=f"split from {task_id}",
            target_file=f"docs/autonomy-splits/{task_id[:8]}-split.md",
            verifiable_by=None,
        )

    def accept_review(self, task_id: str):
        return self.accept_review_result(task_id).task

    def accept_review_result(self, task_id: str):
        self.accepted.append(task_id)
        task = make_microtask(
            source_type="failing_test",
            target_file="test_calc.py",
            verifiable_by="pytest test_calc.py::test_add",
            acceptance="exit_code==0",
            error_message="pytest lastfailed: test_calc.py::test_add",
        )
        task.id = task_id
        task.status = "passed"
        task.last_test_output = "accepted and merged at abc1234; exported to /tmp/demo.html"
        return AcceptReviewResult(
            task=task,
            sha="abc1234",
            delivery=DeliveryResult(
                path="/tmp/demo.html",
                attempted=True,
                exported=True,
                opened=False,
            ),
        )

    def dismiss_task(self, task_id: str, *, reason: str = ""):
        self.dismissed.append((task_id, reason))
        task = make_microtask(
            source_type="lint",
            target_file="x.py",
            verifiable_by="ruff check x.py",
            acceptance="exit_code==0",
            error_message="E501",
        )
        task.id = task_id
        task.status = "dismissed"
        return task

    def dismiss_tasks(self, *, statuses, reason="", older_than_hours=None, limit=100):
        self.bulk_payloads.append({
            "statuses": statuses,
            "reason": reason,
            "older_than_hours": older_than_hours,
            "limit": limit,
        })
        return BulkDismissReport(dismissed=2, skipped=[{"id": "fresh", "reason": "too_new"}])

    def review_task(self, task_id: str, *, max_diff_chars: int = 20000):
        self.review_payloads.append({"task_id": task_id, "max_diff_chars": max_diff_chars})
        return {
            "task": {"id": task_id, "status": "pending_review"},
            "branch": f"lengxb/autonomy/{task_id}",
            "base_sha": "a" * 40,
            "head_sha": "b" * 40,
            "stat": " calc.py | 2 +-",
            "diff": "diff --git a/calc.py b/calc.py\n",
            "diff_truncated": False,
            "can_fast_forward": True,
        }

    def review_artifact(self, task_id: str, *, path=None, max_chars: int = 60000):
        self.artifact_payloads.append({
            "task_id": task_id,
            "path": path,
            "max_chars": max_chars,
        })
        return {
            "task": {"id": task_id, "status": "pending_review"},
            "path": path or "frontend/public/demo/page.html",
            "size": 42,
            "content": "<!doctype html><html><body>ok</body></html>",
            "content_truncated": False,
            "preview_kind": "html",
            "language": "html",
        }

    def reconcile_reviews(self, *, limit: int = 500):
        self.reconcile_payloads.append({"limit": limit})
        return ReviewReconcileReport(checked=3, repaired=2, intact=1)

    def reconcile_running(self, *, older_than_seconds: float = 1800, limit: int = 100):
        self.running_payloads.append({
            "older_than_seconds": older_than_seconds,
            "limit": limit,
        })
        return RunningReconcileReport(checked=1, repaired=1, still_running=0)


def _client(runner) -> TestClient:
    app = FastAPI()
    app.include_router(autonomy_v2.router, prefix="/api/autonomy/v2")
    app.dependency_overrides[autonomy_v2.runtime] = lambda: SimpleNamespace(task_runner=runner)
    return TestClient(app)


def test_accept_task_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post("/api/autonomy/v2/tasks/t1/accept")

    assert response.status_code == 200
    body = response.json()
    assert body["task"]["status"] == "passed"
    assert body["acceptance"]["sha"] == "abc1234"
    assert body["acceptance"]["delivery"] == {
        "path": "/tmp/demo.html",
        "attempted": True,
        "exported": True,
        "opened": False,
        "error": "",
    }
    assert runner.accepted == ["t1"]


def test_create_task_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post(
        "/api/autonomy/v2/tasks",
        json={
            "goal": "做一个可打开的贪吃蛇页面",
            "target_file": "frontend/public/demo/snake.html",
            "verifiable_by": "python -c pass",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["task"]["source_type"] == "manual"
    assert body["task"]["target_file"] == "frontend/public/demo/snake.html"
    assert body["counts"] == {"dismissed": 2}
    assert runner.manual_payloads == [{
        "goal": "做一个可打开的贪吃蛇页面",
        "target_file": "frontend/public/demo/snake.html",
        "verifiable_by": "python -c pass",
    }]


def test_discover_route_exposes_skipped_failure_learning_gate():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post("/api/autonomy/v2/discover")

    assert response.status_code == 200
    body = response.json()
    assert body["by_source"] == {"failure_event": 0}
    assert body["skipped"] == [{
        "source_type": "failure_event",
        "failure_class": "no_tool_call",
        "status": "stalled",
        "reason": "requires_split_or_manual_review",
    }]


def test_spawn_next_task_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post("/api/autonomy/v2/tasks/plan-1/spawn-next")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["task"]["source_type"] == "manual"
    assert body["task"]["target_file"] == "backend/tests/test_commander_fallback.py"
    assert body["counts"] == {"dismissed": 2}
    assert runner.spawned_from == ["plan-1"]


def test_spawn_next_task_route_can_run_spawned_task():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post("/api/autonomy/v2/tasks/plan-1/spawn-next?run=1")

    assert response.status_code == 200
    body = response.json()
    assert body["task"]["status"] == "pending_review"
    assert body["outcome"]["action"] == "passed"
    assert body["outcome"]["test_status"] == "passed"
    assert body["outcome"]["diagnosis"]["summary"] == "验证通过，已进入待审核。"
    assert runner.spawned_from == ["plan-1"]
    assert runner.run_payloads == [body["task"]["id"]]


def test_run_task_route_returns_readable_failure_diagnosis():
    class FailingRunner(FakeRunner):
        def run_task(self, task_id: str):
            self.run_payloads.append(task_id)
            if self.spawned_task is not None:
                self.spawned_task.status = "pending"
                self.spawned_task.last_test_output = "#1 apply→FAIL: patch generator produced no diff"
            return SimpleNamespace(
                task_id=task_id,
                action="reverted",
                detail="#1 apply→FAIL: patch generator produced no diff",
                test_result=None,
                branch=None,
                sha=None,
                elapsed_ms=11.0,
            )

    runner = FailingRunner()
    task = runner.create_manual_task(
        goal="失败摘要烟测",
        target_file="backend/tests/test_commander_fallback.py",
        verifiable_by="pytest backend/tests/test_commander_fallback.py -q",
    )
    client = _client(runner)

    response = client.post(f"/api/autonomy/v2/tasks/{task.id}/run")

    assert response.status_code == 200
    body = response.json()
    assert body["outcome"]["action"] == "reverted"
    diagnosis = body["outcome"]["diagnosis"]
    assert diagnosis["can_retry"] is True
    assert diagnosis["can_split"] is True
    assert "没有生成可应用的补丁" in diagnosis["summary"]
    assert "把任务拆得更小" in diagnosis["next_action"]


def test_split_small_task_route_can_run_smaller_task():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post("/api/autonomy/v2/tasks/failed-1/split-small?run=1")

    assert response.status_code == 200
    body = response.json()
    assert body["task"]["status"] == "pending_review"
    assert body["task"]["target_file"] == "docs/autonomy-splits/failed-1-split.md"
    assert body["outcome"]["action"] == "passed"
    assert body["outcome"]["diagnosis"]["summary"] == "验证通过，已进入待审核。"
    assert runner.split_payloads == ["failed-1"]
    assert runner.run_payloads == [body["task"]["id"]]


def test_task_list_marks_review_availability():
    runner = FakeRunner()
    task = make_microtask(
        source_type="failing_test",
        target_file="test_calc.py",
        verifiable_by="pytest test_calc.py::test_add",
        acceptance="exit_code==0",
        error_message="pytest lastfailed: test_calc.py::test_add",
    )
    task.status = "pending_review"
    task.branch_name = "lengxb/autonomy/live"
    runner.store = SimpleNamespace(
        counts=lambda: {"pending_review": 1},
        list_by_status=lambda statuses, limit=200: [task],
    )
    client = _client(runner)

    response = client.get("/api/autonomy/v2/tasks")

    assert response.status_code == 200
    assert response.json()["items"][0]["review_available"] is True


def test_review_task_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.get("/api/autonomy/v2/tasks/t-review/review?max_diff_chars=1234")

    assert response.status_code == 200
    body = response.json()
    assert body["branch"] == "lengxb/autonomy/t-review"
    assert body["can_fast_forward"] is True
    assert runner.review_payloads == [{"task_id": "t-review", "max_diff_chars": 1234}]


def test_review_artifact_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.get(
        "/api/autonomy/v2/tasks/t-review/artifact"
        "?path=frontend/public/demo/page.html&max_chars=1234"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["preview_kind"] == "html"
    assert body["content"].startswith("<!doctype html>")
    assert runner.artifact_payloads == [{
        "task_id": "t-review",
        "path": "frontend/public/demo/page.html",
        "max_chars": 1234,
    }]


def test_dismiss_task_route_forwards_reason():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post(
        "/api/autonomy/v2/tasks/t2/dismiss",
        json={"reason": "not useful"},
    )

    assert response.status_code == 200
    assert response.json()["task"]["status"] == "dismissed"
    assert runner.dismissed == [("t2", "not useful")]


def test_lifecycle_error_maps_to_http_status():
    class FailingRunner(FakeRunner):
        def accept_review(self, task_id: str):
            raise TaskLifecycleError("cannot accept", status_code=400)

        def accept_review_result(self, task_id: str):
            raise TaskLifecycleError("cannot accept", status_code=400)

    client = _client(FailingRunner())

    response = client.post("/api/autonomy/v2/tasks/t3/accept")

    assert response.status_code == 400
    assert response.json()["detail"] == "cannot accept"


def test_bulk_dismiss_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post(
        "/api/autonomy/v2/tasks/bulk-dismiss",
        json={
            "statuses": ["quarantined", "reverted"],
            "reason": "cleanup",
            "limit": 25,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["dismissed"] == 2
    assert body["skipped"] == [{"id": "fresh", "reason": "too_new"}]
    assert body["counts"] == {"dismissed": 2}
    assert runner.bulk_payloads == [{
        "statuses": ["quarantined", "reverted"],
        "reason": "cleanup",
        "older_than_hours": None,
        "limit": 25,
    }]


def test_reconcile_reviews_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post("/api/autonomy/v2/tasks/reconcile-reviews", json={"limit": 50})

    assert response.status_code == 200
    body = response.json()
    assert body["checked"] == 3
    assert body["repaired"] == 2
    assert body["intact"] == 1
    assert body["counts"] == {"dismissed": 2}
    assert runner.reconcile_payloads == [{"limit": 50}]


def test_reconcile_running_route_calls_runner():
    runner = FakeRunner()
    client = _client(runner)

    response = client.post(
        "/api/autonomy/v2/tasks/reconcile-running",
        json={"older_than_seconds": 60, "limit": 10},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["checked"] == 1
    assert body["repaired"] == 1
    assert body["still_running"] == 0
    assert body["counts"] == {"dismissed": 2}
    assert runner.running_payloads == [{
        "older_than_seconds": 60.0,
        "limit": 10,
    }]


def test_stats_route_uses_durable_store_stats():
    runner = FakeRunner()
    runner.stats.total_ticks = 0
    client = _client(runner)

    response = client.get("/api/autonomy/v2/stats")

    assert response.status_code == 200
    body = response.json()
    assert body["stats"]["total_ticks"] == 1
    assert body["stats"]["productive_ticks"] == 1
    assert body["live_stats"]["total_ticks"] == 0
    assert body["recent_ticks"] == [{"id": "tick-1", "action": "passed"}]


def test_failure_learning_route_reads_journals(tmp_path):
    runner = FakeRunner(project_root=tmp_path)
    event = FailureEventJournal(tmp_path / "data" / "failure_events.jsonl").append(
        source="didnt_act",
        user_signal="didnt_act_button",
        assistant_text="我来处理但没动作",
    )
    FailureTaskOutcomeJournal(
        tmp_path / "data" / "autonomy" / "failure_task_outcomes.jsonl"
    ).append(
        task_id="task-1",
        failure_class="no_tool_call",
        failure_ids=[event.id],
        linked_failure_count=1,
        action="passed",
        target_file="backend/core/commander.py",
        verifiable_by="pytest backend/tests/test_unfulfilled_intent_guard.py -q",
        test_status="passed",
    )
    client = _client(runner)

    response = client.get("/api/autonomy/v2/failure-learning")

    assert response.status_code == 200
    body = response.json()
    assert body["totals"]["verified_outcomes"] == 1
    item = body["classes"][0]
    assert item["failure_class"] == "no_tool_call"
    assert item["status"] == "covered"
    assert item["covered_failure_ids"] == [event.id]
