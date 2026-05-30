import asyncio

from backend.api.routes.conversations import create_message
from backend.api.schemas import ConversationInput


class _MemoryHooks:
    async def auto_recall(self, message: str):
        return [{"summary": "你好"}]

    def format_recall_context(self, results):
        return "[相关记忆]\n- [knowledge] 你好"


class _Commander:
    def __init__(self):
        self.seen = None
        self.session_context = None

    async def handle_message(self, text: str, channel: str = "web", session_context: str = ""):
        self.seen = text
        self.session_context = session_context
        return {"text": "ok"}


class _Runtime:
    def __init__(self):
        self.memory_hooks = _MemoryHooks()
        self.session_manager = None
        self.commander = _Commander()

    def touch_activity(self, source: str):
        self.source = source


def test_conversation_route_does_not_prepend_recall_context_to_user_message():
    rt = _Runtime()

    result = asyncio.run(
        create_message(ConversationInput(message="你的联网能力现在能用吗", channel="web"), rt=rt)
    )

    assert result["result"]["text"] == "ok"
    assert rt.commander.seen == "你的联网能力现在能用吗"
    assert "[相关记忆]" not in rt.commander.seen


class _SessionManager:
    def __init__(self):
        self.messages = []
        self.session = type("Session", (), {"id": "session-1"})()

    def get_or_create(self):
        return self.session

    def add_message(self, session_id: str, role: str, content: str):
        self.messages.append({"role": role, "content": content})

    def get_messages(self, session_id: str, limit: int = 20):
        return self.messages[-limit:]


def test_conversation_route_passes_recent_session_context():
    rt = _Runtime()
    rt.session_manager = _SessionManager()
    rt.session_manager.add_message("session-1", "user", "你现在能控制本地终端了吗")
    rt.session_manager.add_message("session-1", "assistant", "可以执行 shell 命令，但交互式终端受限")

    result = asyncio.run(
        create_message(ConversationInput(message="我说的是交互", channel="web"), rt=rt)
    )

    assert result["result"]["text"] == "ok"
    assert rt.commander.seen == "我说的是交互"
    assert "本地终端" in rt.commander.session_context
    assert "交互式终端" in rt.commander.session_context
