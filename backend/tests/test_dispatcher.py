import asyncio

from backend.core.dispatcher import Dispatcher
from backend.memory.sqlite_backend import SQLiteBackend


class _Logger:
    def exception(self, *_args, **_kwargs):
        pass


class _Tools:
    def __init__(self, result):
        self.result = result

    def get(self, name):
        if name != "demo":
            return None
        return lambda **_kwargs: self.result


class _EchoTools:
    def get(self, _name):
        return lambda **kwargs: {"ok": True, "kwargs": kwargs}


def test_dispatcher_preserves_tool_business_failure():
    dispatcher = Dispatcher(_Tools({"ok": False, "error": "semantic failure"}), _Logger())

    result = asyncio.run(dispatcher.dispatch("demo"))

    assert result["ok"] is False
    assert result["result"]["error"] == "semantic failure"


def test_dispatcher_treats_not_found_status_as_failure():
    dispatcher = Dispatcher(_Tools({"status": "not_found"}), _Logger())

    result = asyncio.run(dispatcher.dispatch("demo"))

    assert result["ok"] is False


def test_dispatcher_accepts_success_payloads():
    dispatcher = Dispatcher(_Tools({"status": "completed"}), _Logger())

    result = asyncio.run(dispatcher.dispatch("demo"))

    assert result["ok"] is True


def test_dispatcher_keeps_recent_traces_in_memory_without_sqlite_tool_traces(tmp_path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    dispatcher = Dispatcher(_Tools({"status": "completed"}), _Logger(), sqlite=sqlite)

    result = asyncio.run(dispatcher.dispatch("demo", {"x": 1}))

    assert result["ok"] is True
    assert dispatcher.recent_traces(1)[0]["tool"] == "demo"
    with sqlite.connect() as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tool_traces'"
        ).fetchone()
    assert row is None


def test_dispatcher_normalizes_model_raw_input_for_web_tools():
    dispatcher = Dispatcher(_EchoTools(), _Logger())

    search = asyncio.run(dispatcher.dispatch("web_search", {"raw_input": "AI news"}))
    fetch = asyncio.run(dispatcher.dispatch("web_fetch", {"raw_input": "https://example.com/page"}))

    assert search["ok"] is True
    assert search["result"]["kwargs"] == {"query": "AI news"}
    assert fetch["ok"] is True
    assert fetch["result"]["kwargs"] == {"url": "https://example.com/page"}
