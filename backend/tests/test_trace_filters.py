"""SQLite trace-run filter behaviour.

The public trace HTTP route was pruned from the core product surface, but the
Commander still records run traces internally. These tests pin the SQL-side
filters (status / session_id / q) and the session_id persistence on
``trace_start_run``.
"""

from __future__ import annotations

from backend.memory.sqlite_backend import SQLiteBackend


def _call(sqlite: SQLiteBackend, **kwargs):
    kwargs.setdefault("limit", 50)
    runs = sqlite.trace_list_runs(**kwargs)
    return {"runs": runs, "count": len(runs)}


def test_trace_start_run_persists_session_id(tmp_path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")

    run_a = sqlite.trace_start_run("天气怎么样", channel="web", session_id="sess-1")
    run_b = sqlite.trace_start_run("你好", channel="web", session_id="sess-2")
    run_c = sqlite.trace_start_run("还有别的吗", channel="web")  # no session

    assert run_a != run_b != run_c

    a = sqlite.trace_get_run(run_a)
    b = sqlite.trace_get_run(run_b)
    c = sqlite.trace_get_run(run_c)
    assert a["session_id"] == "sess-1"
    assert b["session_id"] == "sess-2"
    assert c["session_id"] is None


def test_trace_list_runs_filters_by_session_id(tmp_path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    sqlite.trace_start_run("a", session_id="sess-1")
    sqlite.trace_start_run("b", session_id="sess-1")
    sqlite.trace_start_run("c", session_id="sess-2")

    res = _call(sqlite, session_id="sess-1")
    assert {r["user_message"] for r in res["runs"]} == {"a", "b"}
    assert res["count"] == 2

    res_other = _call(sqlite, session_id="sess-2")
    assert {r["user_message"] for r in res_other["runs"]} == {"c"}


def test_trace_list_runs_filters_by_free_text_query(tmp_path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    sqlite.trace_start_run("北京今天天气怎么样")
    sqlite.trace_start_run("上海天气")
    sqlite.trace_start_run("记一下明天的会议")

    res = _call(sqlite, q="天气")
    assert {r["user_message"] for r in res["runs"]} == {
        "北京今天天气怎么样", "上海天气",
    }
    assert res["count"] == 2


def test_trace_list_runs_query_is_case_insensitive(tmp_path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    sqlite.trace_start_run("Today's weather in Beijing")
    sqlite.trace_start_run("other question")

    res = _call(sqlite, q="BEIJING")
    assert {r["user_message"] for r in res["runs"]} == {"Today's weather in Beijing"}


def test_trace_list_runs_composes_status_session_and_text(tmp_path):
    """All three filters must AND together — picking the exact row a
    user expects when narrowing a busy console."""
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    rid_a = sqlite.trace_start_run("北京天气", session_id="sess-1")
    sqlite.trace_start_run("上海天气", session_id="sess-1")
    sqlite.trace_start_run("北京景点", session_id="sess-2")
    sqlite.trace_finish_run(rid_a, status="completed", final_reply="ok",
                             total_tool_calls=0, total_steps=1, elapsed_ms=10)

    # completed + sess-1 + "天气" → only "北京天气"
    res = _call(sqlite, status="completed", session_id="sess-1", q="天气")
    assert res["count"] == 1
    assert res["runs"][0]["user_message"] == "北京天气"
    assert res["runs"][0]["session_id"] == "sess-1"
    assert res["runs"][0]["status"] == "completed"


def test_trace_list_runs_legacy_rows_without_session_id_remain_listed(tmp_path):
    """Pre-migration rows have session_id=NULL; the filter must not
    drop them when no session_id filter is supplied."""
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    # Insert a row directly without going through trace_start_run so
    # the migration is the only thing that could fill session_id.
    import time, uuid
    with sqlite.connect() as conn:
        conn.execute(
            "INSERT INTO agent_runs (id, user_message, channel, status, created_at) "
            "VALUES (?, ?, 'web', 'completed', ?)",
            (uuid.uuid4().hex, "legacy row", time.time()),
        )
    sqlite.trace_start_run("new row", session_id="sess-1")

    res = _call(sqlite)
    assert {r["user_message"] for r in res["runs"]} == {"legacy row", "new row"}
