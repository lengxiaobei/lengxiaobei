"""Impact tracking + stall detection tests.

The old autonomy loop is gone, but the impact classifier remains useful for
FailureEvent/MicroTask reporting: self-referential reports must not count as
real product work.
"""

from __future__ import annotations

from backend.autonomy.impact import (
    build_impact_report,
    classify_change,
    goal_status_summary,
    is_goal_stalled,
)


# ── classify_change ───────────────────────────────────────────────


def test_classify_self_refs():
    assert classify_change("data/autonomy/audit.jsonl") == "self_ref"
    assert classify_change("data/autonomy/code_snapshot.md") == "self_ref"
    assert classify_change("data/autonomy/analysis_x.md") == "self_ref"
    assert classify_change("data/autonomy/state.json") == "self_ref"


def test_classify_test_files():
    assert classify_change("backend/tests/test_x.py") == "test_added"
    assert classify_change("backend/tests/foo/test_y.py") == "test_added"
    assert classify_change("tests/conftest.py") == "test_added"


def test_classify_bug_fixes_in_product_code():
    assert classify_change("backend/core/commander.py") == "bug_fix"
    assert classify_change("backend/api/routes/skills.py") == "bug_fix"
    assert classify_change("frontend/src/pages/MemoryPage.tsx") == "bug_fix"


def test_classify_autonomy_subsystem_changes():
    # Files in backend/autonomy/ are still considered "feature" — they
    # could be real new capability classes, not just stubs.
    assert classify_change("backend/autonomy/task_runner.py") == "feature"


def test_classify_dependency_manifests():
    assert classify_change("requirements.txt") == "dep"
    assert classify_change("pyproject.toml") == "dep"
    assert classify_change("package.json") == "dep"


def test_classify_docs_outside_autonomy():
    assert classify_change("README.md") == "docs_only"
    assert classify_change("docs/architecture.rst") == "docs_only"


# ── build_impact_report ───────────────────────────────────────────


def test_impact_report_counts_categories():
    files = [
        "data/autonomy/audit.jsonl",
        "data/autonomy/analysis_x.md",
        "backend/core/commander.py",
        "backend/tests/test_x.py",
        "frontend/src/pages/Foo.tsx",
        "README.md",
        "requirements.txt",
        "backend/autonomy/task_runner.py",
    ]
    report = build_impact_report(files)
    assert report.by_category["self_ref"] == 2
    assert report.by_category["bug_fix"] == 2
    assert report.by_category["test_added"] == 1
    assert report.by_category["docs_only"] == 1
    assert report.by_category["dep"] == 1
    assert report.by_category["feature"] == 1
    assert report.is_productive() is True


def test_impact_report_self_only_not_productive():
    report = build_impact_report([
        "data/autonomy/audit.jsonl",
        "data/autonomy/code_snapshot.md",
        "data/autonomy/analysis_x.md",
    ])
    assert report.is_productive() is False
    assert report.tests_added == []
    assert report.bugs_fixed == []
    assert report.features == []


def test_impact_report_handles_empty():
    report = build_impact_report([])
    assert report.is_productive() is False
    assert report.by_category == {}


# ── is_goal_stalled ──────────────────────────────────────────────


def _evidence(files: list[str], productive: bool = True) -> dict:
    return {
        "ts": 0.0,
        "code_changed": bool(files),
        "files_changed": files,
        "impact": build_impact_report(files).to_dict(),
    }


def test_stall_detection_flags_unproductive_window():
    goal = {
        "evidence": [
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/code_snapshot.md"]),
            _evidence(["data/autonomy/analysis_x.md"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/code_snapshot.md"]),
        ],
    }
    assert is_goal_stalled(goal, window=5) is True


def test_stall_detection_lets_one_productive_through():
    goal = {
        "evidence": [
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["backend/core/commander.py"]),  # productive
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/audit.jsonl"]),
        ],
    }
    assert is_goal_stalled(goal, window=5) is False


def test_stall_detection_needs_full_window():
    goal = {
        "evidence": [
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/audit.jsonl"]),
        ],
    }
    # Only 3 entries, window=5 → not enough data, don't flag
    assert is_goal_stalled(goal, window=5) is False


def test_stall_detection_counts_test_adds():
    goal = {
        "evidence": [
            _evidence(["backend/tests/test_new_thing.py"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/audit.jsonl"]),
        ],
    }
    # Test added → not stalled
    assert is_goal_stalled(goal, window=5) is False


# ── goal_status_summary ─────────────────────────────────────────


def test_goal_status_summary_rollup():
    goal = {
        "attempts": 10,
        "evidence": [
            _evidence(["backend/core/x.py"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["backend/tests/test_y.py"]),
            _evidence(["data/autonomy/audit.jsonl"]),
            _evidence(["data/autonomy/code_snapshot.md"]),
        ],
    }
    s = goal_status_summary(goal)
    assert s["attempts"] == 10
    assert s["productive_ticks"] == 2
    assert s["tests_added_total"] == 1
    assert s["real_code_changes"] == 2  # 1 bug_fix + 1 test_added
    assert s["self_ref_changes"] == 3
    assert s["stalled"] is False


def test_goal_status_summary_stalled_true():
    goal = {
        "attempts": 5,
        "evidence": [_evidence(["data/autonomy/audit.jsonl"]) for _ in range(5)],
    }
    s = goal_status_summary(goal)
    assert s["stalled"] is True
    assert s["productive_ticks"] == 0
    assert s["real_code_changes"] == 0
