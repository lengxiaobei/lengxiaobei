import asyncio
import json
from pathlib import Path

from backend.api.routes.conversations import (
    _assistant_message_metadata,
    create_message,
    record_failure_event,
)
from backend.api.schemas import ConversationInput, FailureFeedbackInput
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

    async def handle_message(self, text: str, channel: str = "web", session_context: str = "", session_id: str | None = None):
        self.seen = text
        self.session_context = session_context
        self.session_id = session_id
        return {"text": "ok"}


class _StructuredCommander:
    async def handle_message(self, text: str, channel: str = "web", session_context: str = "", session_id: str | None = None):
        return {
            "text": "读完了",
            "plan": {
                "intent": "local_file_read",
                "tool": "filesystem_read",
                "args": {"path": "backend/core/commander.py"},
                "reason": "用户请求读取明确本地文件",
            },
            "task_contract": {
                "objective": text,
                "kind": "local_work",
                "capabilities": ["local_work"],
                "requires_tools": True,
                "artifact_expected": False,
                "verification_required": False,
                "browser_expected": False,
                "acceptance_checks": ["读取明确路径或文件名，并把内容/摘要直接返回给用户"],
                "preferred_tools": ["filesystem_read"],
                "reason": "user expects local file or artifact work",
            },
            "task_assessment": {
                "status": "completed",
                "productive": True,
                "reason": "work completed",
                "evidence": {
                    "tools_used": ["filesystem_read"],
                    "files_read": ["backend/core/commander.py"],
                    "files_changed": [],
                    "commands_run": [],
                    "web_queries": [],
                    "browser_actions": [],
                    "artifacts": [],
                    "verification": [],
                    "failures": [],
                },
            },
            "task_run": {
                "id": "run-structured",
                "session_id": "session-1",
                "objective": text,
                "kind": "local_work",
                "status": "completed",
                "plan": ["读取明确路径或文件名，并把内容/摘要直接返回给用户"],
                "actions": [{"label": "读取 1 个文件", "status": "done"}],
                "evidence": {"files_read": ["backend/core/commander.py"]},
                "artifacts": [],
                "verification": {
                    "status": "not_required",
                    "summary": "这轮不需要额外检查。",
                    "checks": [],
                },
                "failure": None,
                "next_actions": [],
                "user_result": "读完了",
            },
            "tool_calls": [
                {"name": "filesystem_read", "args": {"path": "backend/core/commander.py"}, "result": "ok"},
            ],
            "iterations": 0,
            "elapsed_ms": 3.0,
            "run_id": "run-structured",
            "skill_hits": [],
        }


def _fast_research_result(text: str, session_id: str | None = None):
    return {
        "text": "挑这 5 条值得关注的 AI 资讯。",
        "plan": {"intent": "fast_research", "tool": None, "args": {}, "reason": "test"},
        "task_contract": {"kind": "research", "objective": text},
        "task_assessment": {"status": "completed", "evidence": {"web_queries": ["https://example.com/feed.xml"]}},
        "task_run": {
            "id": "run-research",
            "session_id": session_id or "",
            "kind": "research",
            "status": "completed",
            "evidence": {"web_queries": ["https://example.com/feed.xml"]},
        },
        "tool_calls": [
            {"name": "web_fetch", "args": {"url": "https://example.com/feed.xml"}, "result": "<rss>raw</rss>"},
        ],
        "iterations": 0,
        "elapsed_ms": 3.0,
        "run_id": "run-research",
        "skill_hits": [],
    }


class _FastResearchCommander:
    async def handle_message(self, text: str, channel: str = "web", session_context: str = "", session_id: str | None = None):
        return _fast_research_result(text, session_id)


class _BlockedCommander:
    async def handle_message(self, text: str, channel: str = "web", session_context: str = "", session_id: str | None = None):
        return {
            "text": "我需要重新拆一下再做。",
            "task_assessment": {
                "status": "stalled",
                "productive": False,
                "reason": "task required tools but no tool was executed",
                "evidence": {
                    "tools_used": [],
                    "files_read": [],
                    "files_changed": [],
                    "commands_run": [],
                    "web_queries": [],
                    "browser_actions": [],
                    "artifacts": [],
                    "verification": [],
                    "failures": [],
                },
            },
            "task_run": {
                "id": "run-blocked",
                "session_id": session_id or "",
                "objective": text,
                "kind": "local_work",
                "status": "blocked",
                "plan": ["调用本地工具完成请求"],
                "actions": [],
                "evidence": {},
                "artifacts": [],
                "verification": {
                    "status": "failed",
                    "summary": "task required tools but no tool was executed",
                    "checks": [],
                },
                "failure": {
                    "layer": "verification",
                    "category": "stalled",
                    "summary": "task required tools but no tool was executed",
                    "next_step": "重新拆成必须调用工具的一步。",
                    "evidence": [],
                },
                "next_actions": [],
                "user_result": "我需要重新拆一下再做。",
            },
            "tool_calls": [],
            "iterations": 0,
            "elapsed_ms": 3.0,
            "run_id": "run-blocked",
            "skill_hits": [],
        }


def test_assistant_metadata_hides_raw_tool_payloads():
    raw_feed = "<rss>" + ("raw feed item " * 100) + "</rss>"

    meta = _assistant_message_metadata({
        "text": "结果已整理",
        "tool_calls": [
            {
                "name": "web_fetch",
                "args": {"url": "https://example.com/feed.xml"},
                "result": {"ok": True, "tool": "web_fetch", "result": raw_feed},
            }
        ],
    }, parent_user_id="u-1")

    assert meta["parent_user_id"] == "u-1"
    assert "skill_hits" not in meta
    assert meta["tool_calls"] == []
    assert "raw feed item " * 20 not in str(meta)


def test_assistant_metadata_hides_fast_research_task_surface():
    meta = _assistant_message_metadata({
        "text": "挑这 5 条值得关注的 AI 资讯。",
        "plan": {"intent": "fast_research", "tool": None, "args": {}, "reason": "test"},
        "task_contract": {"kind": "research"},
        "task_assessment": {"status": "completed"},
        "task_run": {"kind": "research", "status": "completed"},
        "tool_calls": [
            {"name": "web_fetch", "args": {"url": "https://example.com/feed.xml"}, "result": "<rss>raw</rss>"},
        ],
    }, parent_user_id="u-1")

    assert meta["parent_user_id"] == "u-1"
    assert meta["plan"]["intent"] == "fast_research"
    assert meta["task_contract"] is None
    assert meta["task_assessment"] is None
    assert meta["task_run"] is None
    assert meta["tool_calls"] == []


class _Runtime:
    def __init__(self, data_dir: Path | None = None):
        self.memory_hooks = _MemoryHooks()
        self.session_manager = None
        self.commander = _Commander()
        self.data_dir = data_dir or Path("/tmp/lengxiaobei-test-data")
        self.events = []

    def touch_activity(self, source: str):
        self.source = source

    def emit(self, event_type: str, payload: dict):
        self.events.append({"type": event_type, "payload": payload})


class _Discovery:
    def __init__(self):
        self.source_types = None

    def run(self, *, source_types=None):
        self.source_types = source_types
        return type(
            "Report",
            (),
            {
                "discovered": 1,
                "inserted": 1,
                "by_source": {"failure_event": 1},
                "skipped": [],
            },
        )()


class _TaskRunner:
    def __init__(self):
        self.discovery = _Discovery()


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

    def add_message(self, session_id: str, role: str, content: str, metadata: dict | None = None):
        self.messages.append({"role": role, "content": content, "metadata": metadata or {}})

    def get_messages(self, session_id: str, limit: int = 20):
        return self.messages[-limit:]

    def get_history(self, session_id: str, limit: int = 20):
        return self.messages[-limit:]


class _ExplicitSessionManager:
    def __init__(self):
        self.sessions = {
            "active-session": type("Session", (), {"id": "active-session"})(),
            "target-session": type("Session", (), {"id": "target-session"})(),
        }
        self.active_id = "active-session"
        self.messages_by_session = {
            "active-session": [
                {"role": "user", "content": "旧会话里在聊 AI 资讯", "metadata": {}},
            ],
            "target-session": [
                {"role": "user", "content": "目标会话里在聊 SQLite 拆分", "metadata": {}},
            ],
        }

    def get_session(self, session_id: str):
        return self.sessions.get(session_id)

    def get_or_create(self):
        return self.sessions[self.active_id]

    def set_active(self, session_id: str):
        if session_id not in self.sessions:
            return False
        self.active_id = session_id
        return True

    def add_message(self, session_id: str, role: str, content: str, metadata: dict | None = None):
        self.messages_by_session.setdefault(session_id, []).append(
            {"role": role, "content": content, "metadata": metadata or {}}
        )

    def get_history(self, session_id: str, limit: int = 20):
        return self.messages_by_session.get(session_id, [])[-limit:]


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


def test_conversation_route_uses_explicit_session_id_not_global_active():
    rt = _Runtime()
    rt.session_manager = _ExplicitSessionManager()

    result = asyncio.run(
        create_message(
            ConversationInput(
                message="继续刚才那个存储拆分",
                channel="web",
                session_id="target-session",
            ),
            rt=rt,
        )
    )

    assert result["result"]["text"] == "ok"
    assert rt.commander.session_id == "target-session"
    assert "SQLite 拆分" in rt.commander.session_context
    assert "AI 资讯" not in rt.commander.session_context
    assert rt.session_manager.messages_by_session["active-session"] == [
        {"role": "user", "content": "旧会话里在聊 AI 资讯", "metadata": {}},
    ]


def test_conversation_route_persists_structured_assistant_metadata():
    rt = _Runtime()
    rt.session_manager = _SessionManager()
    rt.commander = _StructuredCommander()

    result = asyncio.run(
        create_message(ConversationInput(message="看下 backend/core/commander.py", channel="web"), rt=rt)
    )

    assert result["result"]["task_contract"] is None
    assert result["result"]["task_assessment"] is None
    assert result["result"]["task_run"]["status"] == "completed"
    assert result["result"]["tool_calls"] == []
    assistant = [m for m in rt.session_manager.messages if m["role"] == "assistant"][-1]
    meta = assistant["metadata"]
    assert meta["plan"]["intent"] == "local_file_read"
    assert meta["task_contract"] is None
    assert meta["task_assessment"] is None
    assert meta["task_run"]["user_result"] == "读完了"
    assert meta["task_run"]["evidence"]["files_read"] == ["backend/core/commander.py"]
    assert meta["tool_calls"] == []
    assert meta["run_id"] == "run-structured"


def test_conversation_route_keeps_fast_research_as_plain_answer():
    rt = _Runtime()
    rt.session_manager = _SessionManager()
    rt.commander = _FastResearchCommander()

    result = asyncio.run(
        create_message(ConversationInput(message="查一下今天最新 AI 资讯", channel="web"), rt=rt)
    )

    public = result["result"]
    assert public["text"].startswith("挑这 5 条")
    assert public["plan"]["intent"] == "fast_research"
    assert public["task_contract"] is None
    assert public["task_assessment"] is None
    assert public["task_run"] is None
    assert public["tool_calls"] == []
    assistant = [m for m in rt.session_manager.messages if m["role"] == "assistant"][-1]
    meta = assistant["metadata"]
    assert meta["task_contract"] is None
    assert meta["task_assessment"] is None
    assert meta["task_run"] is None
    assert meta["tool_calls"] == []


def test_conversation_route_auto_journals_blocked_task_run(tmp_path):
    rt = _Runtime(data_dir=tmp_path)
    rt.session_manager = _SessionManager()
    rt.commander = _BlockedCommander()
    rt.task_runner = _TaskRunner()

    result = asyncio.run(
        create_message(ConversationInput(message="帮我打开桌面文档", channel="web"), rt=rt)
    )

    assert result["result"]["task_run"]["status"] == "blocked"
    lines = (tmp_path / "failure_events.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[-1])
    assert event["source"] == "no_tool_call"
    assert event["session_id"] == "session-1"
    assert event["message_id"] == "run-blocked"
    assert "auto_task_failure status=blocked" in event["user_signal"]
    assert "帮我打开桌面文档" in event["user_signal"]
    assert rt.task_runner.discovery.source_types == {"failure_event"}
    assert rt.events[-1]["type"] == "failure_event.recorded"
    assert rt.events[-1]["payload"]["auto"] is True
    assert rt.events[-1]["payload"]["discovered_tasks"] == 1


def test_conversation_route_includes_recent_local_artifact_context():
    rt = _Runtime()
    rt.session_manager = _SessionManager()
    rt.session_manager.add_message("session-1", "user", "给我做一个贪吃蛇小游戏")
    rt.session_manager.add_message(
        "session-1",
        "assistant",
        "本地产物做好了",
        metadata={
            "plan": {
                "intent": "local_html_artifact",
                "args": {
                    "title": "贪吃蛇小游戏",
                    "kind": "snake",
                    "path": "/tmp/lengxiaobei-artifacts/snake/index.html",
                    "open_after_create": True,
                },
            },
            "tool_calls": [
                {
                    "name": "filesystem_write",
                    "args": {"path": "/tmp/lengxiaobei-artifacts/snake/index.html"},
                },
                {
                    "name": "filesystem_write",
                    "args": {"path": "/tmp/贪吃蛇小游戏 启动.command"},
                },
            ],
        },
    )

    result = asyncio.run(
        create_message(ConversationInput(message="把刚才那个改快点，加难度选择", channel="web"), rt=rt)
    )

    assert result["result"]["text"] == "ok"
    assert "[recent_local_artifact]" in rt.commander.session_context
    assert "/tmp/lengxiaobei-artifacts/snake/index.html" in rt.commander.session_context
    assert "/tmp/贪吃蛇小游戏 启动.command" in rt.commander.session_context
    assert '"kind": "snake"' in rt.commander.session_context


def test_conversation_route_uses_task_run_artifacts_for_recent_local_context():
    rt = _Runtime()
    rt.session_manager = _SessionManager()
    rt.session_manager.add_message("session-1", "user", "给我做一个番茄钟")
    rt.session_manager.add_message(
        "session-1",
        "assistant",
        "番茄钟做好了",
        metadata={
            "task_run": {
                "id": "run-local-artifact",
                "session_id": "session-1",
                "objective": "番茄钟",
                "kind": "local_artifact",
                "status": "completed",
                "plan": [],
                "actions": [],
                "evidence": {},
                "artifacts": [
                    {
                        "path": "/tmp/lengxiaobei-artifacts/pomodoro/index.html",
                        "kind": "html",
                        "label": "本地页面",
                        "actions": ["open", "install", "remove"],
                    },
                    {
                        "path": "/tmp/lengxiaobei-artifacts/pomodoro/preview.png",
                        "kind": "image",
                        "label": "预览截图",
                        "actions": [],
                    },
                    {
                        "path": "/tmp/番茄钟 启动.command",
                        "kind": "launcher",
                        "label": "桌面入口",
                        "actions": ["open", "remove"],
                    },
                ],
                "verification": {"status": "passed", "summary": "检查通过", "checks": []},
                "failure": None,
                "next_actions": [],
                "user_result": "番茄钟做好了",
            },
        },
    )

    result = asyncio.run(
        create_message(ConversationInput(message="打开刚才那个", channel="web"), rt=rt)
    )

    assert result["result"]["text"] == "ok"
    assert "[recent_local_artifact]" in rt.commander.session_context
    assert "/tmp/lengxiaobei-artifacts/pomodoro/index.html" in rt.commander.session_context
    assert "/tmp/番茄钟 启动.command" in rt.commander.session_context
    assert '"intent": "local_html_artifact"' in rt.commander.session_context


def test_conversation_route_uses_recent_installed_launcher_context():
    rt = _Runtime()
    rt.session_manager = _SessionManager()
    rt.session_manager.add_message("session-1", "user", "给我做一个贪吃蛇小游戏")
    rt.session_manager.add_message(
        "session-1",
        "assistant",
        "「贪吃蛇小游戏」做好了",
        metadata={
            "plan": {
                "intent": "local_html_artifact",
                "args": {
                    "title": "贪吃蛇小游戏",
                    "kind": "snake",
                    "path": "/tmp/lengxiaobei-artifacts/snake/index.html",
                    "open_after_create": True,
                },
            },
            "tool_calls": [
                {
                    "name": "filesystem_write",
                    "args": {"path": "/tmp/lengxiaobei-artifacts/snake/index.html"},
                },
            ],
        },
    )
    rt.session_manager.add_message("session-1", "user", "把刚才那个装到桌面")
    rt.session_manager.add_message(
        "session-1",
        "assistant",
        "「贪吃蛇小游戏」的桌面入口装好了",
        metadata={
            "plan": {
                "intent": "install_recent_artifact",
                "args": {
                    "title": "贪吃蛇小游戏",
                    "kind": "snake",
                    "path": "/tmp/lengxiaobei-artifacts/snake/index.html",
                    "launcher_path": "/tmp/贪吃蛇小游戏 启动.command",
                },
            },
            "tool_calls": [
                {
                    "name": "filesystem_write",
                    "args": {"path": "/tmp/贪吃蛇小游戏 启动.command"},
                },
            ],
        },
    )

    result = asyncio.run(
        create_message(ConversationInput(message="启动刚才那个桌面入口", channel="web"), rt=rt)
    )

    assert result["result"]["text"] == "ok"
    assert "[recent_local_artifact]" in rt.commander.session_context
    assert "/tmp/lengxiaobei-artifacts/snake/index.html" in rt.commander.session_context
    assert "/tmp/贪吃蛇小游戏 启动.command" in rt.commander.session_context


def test_conversation_route_includes_recent_markdown_artifact_context():
    rt = _Runtime()
    rt.session_manager = _SessionManager()
    rt.session_manager.add_message("session-1", "user", "写一份冷小北优化计划文档")
    rt.session_manager.add_message(
        "session-1",
        "assistant",
        "「冷小北优化计划文档.md」写好了",
        metadata={
            "plan": {
                "intent": "local_markdown_artifact",
                "args": {
                    "title": "冷小北优化计划文档",
                    "kind": "markdown",
                    "path": "/tmp/lengxiaobei-artifacts/plan/冷小北优化计划文档.md",
                    "open_after_create": False,
                },
            },
            "tool_calls": [
                {
                    "name": "filesystem_write",
                    "args": {"path": "/tmp/lengxiaobei-artifacts/plan/冷小北优化计划文档.md"},
                },
            ],
        },
    )

    result = asyncio.run(
        create_message(ConversationInput(message="打开刚才那份文档", channel="web"), rt=rt)
    )

    assert result["result"]["text"] == "ok"
    assert "[recent_local_artifact]" in rt.commander.session_context
    assert '"intent": "local_markdown_artifact"' in rt.commander.session_context
    assert "/tmp/lengxiaobei-artifacts/plan/冷小北优化计划文档.md" in rt.commander.session_context
    assert '"kind": "markdown"' in rt.commander.session_context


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


def test_record_failure_event_route_writes_user_feedback(tmp_path):
    rt = _Runtime(data_dir=tmp_path)
    rt.task_runner = _TaskRunner()

    result = asyncio.run(
        record_failure_event(
            FailureFeedbackInput(
                source="didnt_act",
                session_id="session-1",
                message_id="a-1",
                user_signal="didnt_act_button",
                user_text="帮我打开桌面上的方案文档并总结有没有用",
                assistant_text="我来处理",
            ),
            rt=rt,
        )
    )

    assert result["ok"] is True
    assert result["event"]["source"] == "didnt_act"
    assert "didnt_act_button" in result["event"]["user_signal"]
    assert "帮我打开桌面上的方案文档" in result["event"]["user_signal"]
    assert result["event"]["suspected_area"] == "commander"
    assert result["event"]["severity"] == "high"
    assert (tmp_path / "failure_events.jsonl").exists()
    assert rt.task_runner.discovery.source_types == {"failure_event"}
    assert rt.events[-1]["type"] == "failure_event.recorded"
    assert rt.events[-1]["payload"]["auto"] is False
    assert rt.events[-1]["payload"]["discovered_tasks"] == 1
