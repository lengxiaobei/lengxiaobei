from __future__ import annotations

from backend.memory.sqlite_backend import SQLiteBackend
from backend.storage.trace_store import SQLiteTraceStore


def test_trace_store_records_run_step_tool_call_and_reflection(tmp_path):
    backend = SQLiteBackend(tmp_path / "agent.db")
    store = SQLiteTraceStore(backend.connect)

    run_id = store.start_run("查一下项目状态", session_id="sess-1")
    step_id = store.add_step(run_id, 1, phase="execute", summary="execute: shell")
    store.add_tool_call(
        run_id,
        "shell_readonly",
        {"command": "git status --short"},
        {"ok": True},
        step_id=step_id,
        elapsed_ms=12.5,
    )
    store.add_reflection(run_id, "completed with evidence", lesson="keep checks scoped")
    store.finish_run(run_id, final_reply="done", total_tool_calls=1, total_steps=1)

    full = store.get_full_run(run_id)

    assert full is not None
    assert full["session_id"] == "sess-1"
    assert full["status"] == "completed"
    assert full["steps"][0]["summary"] == "execute: shell"
    assert full["tool_calls"][0]["args"]["command"] == "git status --short"
    assert full["tool_calls"][0]["ok"] is True
    assert full["reflections"][0]["lesson"] == "keep checks scoped"


def test_sqlite_backend_trace_methods_delegate_to_trace_store(tmp_path):
    backend = SQLiteBackend(tmp_path / "agent.db")

    run_id = backend.trace_start_run("hello", session_id="sess-2")
    backend.trace_finish_run(run_id, final_reply="ok")

    assert backend.trace_get_run(run_id)["session_id"] == "sess-2"
    assert backend.trace_list_runs(session_id="sess-2")[0]["id"] == run_id

