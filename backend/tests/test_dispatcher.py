import asyncio

from backend.core.dispatcher import Dispatcher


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
