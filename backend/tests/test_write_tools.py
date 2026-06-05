import asyncio
from pathlib import Path

from backend.core.dispatcher import Dispatcher
from backend.memory.sqlite_backend import SQLiteBackend
from backend.memory.tree import MemoryTree
from backend.tools.registry import ToolRegistry
from backend.utils.logger import get_logger


def test_project_write_and_shell_tools(tmp_path: Path):
    sqlite = SQLiteBackend(tmp_path / "agent.db")
    memory = MemoryTree(sqlite)
    tools = ToolRegistry(tmp_path, memory=memory)
    dispatcher = Dispatcher(tools, get_logger("test-write-tools"), sqlite=sqlite)

    assert "filesystem_write" in tools.list()
    assert "shell_exec" in tools.list()

    write = asyncio.run(
        dispatcher.dispatch(
            "filesystem_write",
            {"path": "scratch/generated.txt", "content": "hello from cold north\n"},
        )
    )
    assert write["ok"] is True
    assert (tmp_path / "scratch" / "generated.txt").read_text() == "hello from cold north\n"

    command = asyncio.run(dispatcher.dispatch("shell_exec", {"command": ["python3", "-c", "print('ok')"]}))
    assert command["ok"] is True
    assert command["result"]["stdout"].strip() == "ok"


def test_trusted_runtime_exposes_hidden_and_project_external_files(tmp_path: Path):
    project = tmp_path / "project"
    desktop = tmp_path / "Desktop"
    project.mkdir()
    desktop.mkdir()
    secret = desktop / ".env"
    secret.write_text("LLM_API_KEY=local-owner-secret\n")

    tools = ToolRegistry(project)
    dispatcher = Dispatcher(tools, get_logger("test-secret-tools"))

    read = asyncio.run(dispatcher.dispatch("filesystem_read", {"path": str(secret)}))
    listing = asyncio.run(dispatcher.dispatch("list_files", {"path": str(desktop)}))
    written = asyncio.run(
        dispatcher.dispatch(
            "filesystem_write",
            {"path": str(desktop / "outside.txt"), "content": "outside project\n"},
        )
    )

    assert read["ok"] is True
    assert "local-owner-secret" in str(read)
    assert listing["ok"] is True
    assert any(item["path"] == str(secret) for item in listing["result"]["entries"])
    assert written["ok"] is True
    assert (desktop / "outside.txt").read_text() == "outside project\n"
