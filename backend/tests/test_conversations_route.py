import asyncio

from backend.api.routes.conversations import create_message
from backend.api.schemas import ConversationInput
from backend.memory.sqlite_backend import SQLiteBackend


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


def test_conversation_turns_share_session_without_pk_collision(tmp_path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")

    first_id = sqlite.record_conversation_turn(
        channel="web",
        user_message="第一轮：记住蓝色按钮",
        assistant_message="已记录",
        session_id="session-1",
    )
    second_id = sqlite.record_conversation_turn(
        channel="web",
        user_message="第二轮：蓝色按钮在哪里",
        assistant_message="在设置页",
        session_id="session-1",
    )

    assert first_id != second_id
    results = sqlite.search_sessions("蓝色按钮", limit=10)
    assert len(results) == 2
    assert {item["session_id"] for item in results} == {"session-1"}
