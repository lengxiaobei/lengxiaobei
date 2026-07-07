from __future__ import annotations

import asyncio

from backend.autonomy import tools as autonomy_tools
from backend.tools.registry import ToolRegistry


def test_list_files_accepts_max_depth_and_limit(tmp_path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "one.txt").write_text("1")
    (tmp_path / "a" / "b").mkdir()
    (tmp_path / "a" / "b" / "two.txt").write_text("2")

    tools = ToolRegistry(tmp_path)
    result = tools.get("list_files")(path=".", max_depth=1, limit=10)

    assert result["type"] == "directory"
    assert result["entries"]
    assert all(str(entry["path"]).count("/") <= 1 for entry in result["entries"])


def test_list_files_ignores_unknown_agent_args(tmp_path) -> None:
    (tmp_path / "x.txt").write_text("x")

    tools = ToolRegistry(tmp_path)
    result = tools.get("list_files")(path=".", max_depth=1, include_hidden=False)

    assert result["entries"][0]["path"] == "x.txt"


def test_registry_exposes_web_search(monkeypatch, tmp_path) -> None:
    async def fake_web_search(args):
        return {"ok": True, "results": f"Result | https://example.com?q={args['query']}"}

    monkeypatch.setattr(autonomy_tools, "web_search", fake_web_search)
    tools = ToolRegistry(tmp_path)

    result = asyncio.run(tools.get("web_search")(query="AI news"))

    assert result["ok"] is True
    assert "AI news" in result["results"]
