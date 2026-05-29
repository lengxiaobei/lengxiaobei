"""Tool implementations for the Agent Loop.

Each tool is an async function (dict[str, Any]) -> Any.
Registered with AgentLoop.register_tool(name, fn).
"""

from __future__ import annotations

import base64
import json
import re
import shlex
import subprocess
import urllib.parse
import urllib.request
from html import unescape
from pathlib import Path
from typing import Any

from backend.config import PROJECT_ROOT


# ── Filesystem ─────────────────────────────────────────────────────────

async def filesystem_write(args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path", "")
    content = args.get("content", "")
    if not path:
        return {"error": "path required"}
    safe_path = _safe_path(path)
    if safe_path is None:
        return {"error": "unsafe path"}
    safe_path.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(safe_path)}


async def filesystem_read(args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path", "")
    if not path:
        return {"error": "path required"}
    safe_path = _safe_path(path)
    if safe_path is None:
        return {"error": "unsafe path"}
    if not safe_path.exists():
        return {"error": f"file not found: {path}"}
    text = safe_path.read_text(encoding="utf-8")
    return {"ok": True, "path": str(safe_path), "content": text[:5000]}


async def filesystem_delete(args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path", "")
    if not path:
        return {"error": "path required"}
    safe_path = _safe_path(path)
    if safe_path is None:
        return {"error": "unsafe path"}
    if safe_path.is_file():
        safe_path.unlink()
    elif safe_path.is_dir():
        return {"error": "refusing to delete directory"}
    return {"ok": True, "path": str(safe_path)}


def _safe_path(path: str) -> Path | None:
    """Resolve path within PROJECT_ROOT."""
    try:
        full = (Path(PROJECT_ROOT) / path).resolve()
        if not str(full).startswith(str(Path(PROJECT_ROOT).resolve())):
            return None
        return full
    except Exception:
        return None


# ── Shell exec ─────────────────────────────────────────────────────────

async def shell_exec(args: dict[str, Any]) -> dict[str, Any]:
    """Execute a command as a list of arguments (no shell=True).

    Accepts ``command`` as either a list of strings or a single string
    (which is split with ``shlex.split``).  Mirrors the safe approach
    used in backend/tools/sandbox.py.
    """
    command = args.get("command", "")
    if not command:
        return {"error": "command required"}
    # Normalize to list
    if isinstance(command, str):
        try:
            cmd_list = shlex.split(command)
        except ValueError as exc:
            return {"error": f"invalid command string: {exc}"}
    elif isinstance(command, list):
        cmd_list = [str(c) for c in command]
    else:
        return {"error": "command must be a string or list of strings"}
    if not cmd_list:
        return {"error": "empty command"}
    # Restrict to PROJECT_ROOT
    try:
        result = subprocess.run(
            cmd_list,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(Path(PROJECT_ROOT)),
        )
        return {
            "ok": result.returncode == 0,
            "returncode": result.returncode,
            "stdout": result.stdout[:5000],
            "stderr": result.stderr[:2000],
        }
    except Exception as exc:
        return {"error": str(exc)}


# ── Web search ────────────────────────────────────────────────────────

async def web_search(args: dict[str, Any]) -> dict[str, Any]:
    query = args.get("query", "")
    if not query:
        return {"error": "query required"}
    q = query.replace("\"", "").replace("'", "")
    errors: list[str] = []

    for provider, searcher in (
        ("gpto", _search_gpto),
        ("bing", _search_bing_html),
        ("duckduckgo", _search_duckduckgo_html),
    ):
        try:
            results = searcher(q)
            if results:
                return {
                    "ok": True,
                    "provider": provider,
                    "results": "\n".join(f"{i + 1}. {item}" for i, item in enumerate(results[:5])),
                }
            errors.append(f"{provider}: no results")
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
    return {"ok": False, "error": "web search failed; " + "; ".join(errors)}


def _http_get_text(url: str, timeout: int = 10) -> str:
    """Use curl — inherits system proxy unlike urllib.request.urlopen."""
    result = subprocess.run(
        ["curl", "-s", "--max-time", str(timeout), "-L", url,
         "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
         "-H", "Accept-Language: zh-CN,zh;q=0.9,en;q=0.8"],
        capture_output=True, text=True,
    )
    return result.stdout


def _search_gpto(query: str) -> list[str]:
    url = f"https://search.gpto.ai/api/v1/search?query={urllib.parse.quote(query)}&count=5"
    data = json.loads(_http_get_text(url))
    results = data.get("results", data) if isinstance(data, dict) else data
    if not isinstance(results, list):
        return [str(results)[:160]] if results else []
    items: list[str] = []
    for item in results[:5]:
        if isinstance(item, dict):
            title = str(item.get("title") or item.get("snippet") or item.get("url") or "").strip()
            url = str(item.get("url") or item.get("link") or "").strip()
            if title:
                items.append(f"{title[:120]} {url}".strip())
    return items


def _search_bing_html(query: str) -> list[str]:
    """Search Bing HTML — extracts title, snippet and cite URL from each result block."""
    url = f"https://www.bing.com/search?q={urllib.parse.quote(query)}"
    html = _http_get_text(url)
    items: list[str] = []
    for block_m in re.finditer(r'<li class="b_algo"[^>]*>(.*?)</li>', html, re.S):
        block = block_m.group(1)
        # Title and Bing redirect link
        a_m = re.search(r'<h2[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not a_m:
            continue
        title = _strip_html(a_m.group(2))
        if not title:
            continue
        # Snippet paragraph
        snippet_m = re.search(r'<p class="b_lineclamp[^"]*"[^>]*>(.*?)</p>', block, re.S)
        snippet = _strip_html(snippet_m.group(1)) if snippet_m else ""
        # Real URL from cite tag (more reliable than base64 decoding)
        cite_m = re.search(r'<cite>(.*?)</cite>', block, re.S)
        real_url = _strip_html(cite_m.group(1)) if cite_m else ""
        # Format: "Title — snippet | url"
        if snippet and real_url:
            item = f"{title[:120]} — {snippet[:100]} | {real_url}"
        elif real_url:
            item = f"{title[:120]} | {real_url}"
        else:
            item = title[:120]
        items.append(item)
        if len(items) >= 5:
            break
    return items


def _search_duckduckgo_html(query: str) -> list[str]:
    url = f"https://duckduckgo.com/html/?q={urllib.parse.quote(query)}"
    html = _http_get_text(url)
    items: list[str] = []
    for match in re.finditer(r'class="result__a"[^>]*href="([^"]+)".*?>(.*?)</a>', html, re.S):
        link = unescape(match.group(1))
        title = _strip_html(match.group(2))
        if title:
            items.append(f"{title[:120]} {link}".strip())
        if len(items) >= 5:
            break
    return items


def _strip_html(value: str) -> str:
    text = re.sub(r"<.*?>", "", value, flags=re.S)
    return unescape(re.sub(r"\s+", " ", text)).strip()


# ── Memory tools ──────────────────────────────────────────────────────

async def memory_search(args: dict[str, Any]) -> dict[str, Any]:
    query = args.get("query", "")
    if not query:
        return {"error": "query required"}
    try:
        from backend.memory.sqlite_backend import SQLiteMemoryBackend
        mem = SQLiteMemoryBackend()
        results = mem.search(query, limit=5)
        return {"ok": True, "results": results}
    except Exception as exc:
        return {"error": str(exc)}


async def memory_recall(args: dict[str, Any]) -> dict[str, Any]:
    limit = args.get("limit", 10)
    try:
        from backend.memory.sqlite_backend import SQLiteMemoryBackend
        mem = SQLiteMemoryBackend()
        recent = mem.list_recent(limit=limit)
        return {"ok": True, "recent": recent}
    except Exception as exc:
        return {"error": str(exc)}


# ── System tools ─────────────────────────────────────────────────────

async def system_status(args: dict[str, Any]) -> dict[str, Any]:
    try:
        from backend.memory.sqlite_backend import SQLiteMemoryBackend
        mem = SQLiteMemoryBackend()
        return {
            "ok": True,
            "memory_nodes": mem.count(),
            "session_uptime": "N/A",
        }
    except Exception as exc:
        return {"error": str(exc)}


async def code_quality(args: dict[str, Any]) -> dict[str, Any]:
    """Run LengXiaobei's code quality suite: compile, tests, missing tests, large files, anti-patterns."""
    try:
        from backend.autonomy.code_quality import run_all_checks
        from backend.config import PROJECT_ROOT

        return run_all_checks(Path(PROJECT_ROOT))
    except Exception as exc:
        return {"error": str(exc)}


async def reflect(args: dict[str, Any]) -> dict[str, Any]:
    topic = args.get("topic", "")
    try:
        from backend.memory.sqlite_backend import SQLiteMemoryBackend
        mem = SQLiteMemoryBackend()
        recent = mem.list_recent(limit=20)
        summary_text = "\n".join(f"[{n.get('node_type')}] {n.get('content','')[:200]}" for n in recent)
        reflection = (
            f"关于「{topic}」的反思：\n"
            f"近期相关记忆 {len(recent)} 条：\n{summary_text[:1000]}\n"
            "基于以上事实，给出诚实、有主见的反思，不要泛泛而谈。"
        )
        return {"ok": True, "reflection": reflection, "recent_count": len(recent)}
    except Exception as exc:
        return {"error": str(exc)}


async def goals(args: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "message": "goal tracking not yet wired to persistence"}


# ── Skill tools ───────────────────────────────────────────────────────

async def skill_list(args: dict[str, Any]) -> dict[str, Any]:
    try:
        from backend.tools.skills_loader import SkillLoader
        loader = SkillLoader(PROJECT_ROOT)
        skills = loader.list_skills()
        return {"ok": True, "skills": skills}
    except Exception as exc:
        return {"error": str(exc)}


# ── Code engineering tools ─────────────────────────────────────────────

async def filesystem_edit(args: dict[str, Any]) -> dict[str, Any]:
    """Precisely replace a unique substring in a project file. Use instead of write for existing files."""
    path = args.get("path", "")
    old_string = args.get("old_string", "")
    new_string = args.get("new_string", "")
    if not path or not old_string:
        return {"error": "path and old_string required"}
    try:
        from backend.tools.builtin import filesystem
        from backend.config import PROJECT_ROOT
        result = filesystem.edit_text(path=path, old_string=old_string, new_string=new_string, root=PROJECT_ROOT)
        return {"ok": True, **result}
    except ValueError as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except Exception as exc:
        return {"error": str(exc)}


async def code_search(args: dict[str, Any]) -> dict[str, Any]:
    """Search for a text pattern in project source files. Returns matches with file paths and line numbers."""
    pattern = args.get("pattern", "")
    path = args.get("path", ".")
    if not pattern:
        return {"error": "pattern required"}
    try:
        from backend.tools.builtin.code_engineer import search_files
        from backend.config import PROJECT_ROOT
        return search_files(pattern=pattern, path=path, root=PROJECT_ROOT)
    except Exception as exc:
        return {"error": str(exc)}


async def list_files(args: dict[str, Any]) -> dict[str, Any]:
    """List files and directories inside the project. Use recursive=True for deep listing."""
    path = args.get("path", ".")
    recursive = args.get("recursive", False)
    try:
        from backend.tools.builtin import filesystem
        from backend.config import PROJECT_ROOT
        return filesystem.list_files(path=path, root=PROJECT_ROOT, recursive=recursive)
    except Exception as exc:
        return {"error": str(exc)}


# ── Tool registry ─────────────────────────────────────────────────────

def register_all(agent_loop: Any) -> None:
    """Register all tools with the agent loop."""
    # Reuse the agent loop's own memory backend instead of creating a new one per call
    _agent_memory = getattr(agent_loop, "memory", None)

    async def _memory_search(args: dict[str, Any]) -> dict[str, Any]:
        query = args.get("query", "")
        if not query:
            return {"error": "query required"}
        try:
            if _agent_memory:
                results = _agent_memory.search(query, limit=5)
            else:
                from backend.memory.sqlite_backend import SQLiteMemoryBackend
                mem = SQLiteMemoryBackend()
                results = mem.search(query, limit=5)
            return {"ok": True, "results": results}
        except Exception as exc:
            return {"error": str(exc)}

    async def _memory_recall(args: dict[str, Any]) -> dict[str, Any]:
        limit = args.get("limit", 10)
        try:
            if _agent_memory:
                recent = _agent_memory.list_recent(limit=limit)
            else:
                from backend.memory.sqlite_backend import SQLiteMemoryBackend
                mem = SQLiteMemoryBackend()
                recent = mem.list_recent(limit=limit)
            return {"ok": True, "recent": recent}
        except Exception as exc:
            return {"error": str(exc)}

    async def _system_status(args: dict[str, Any]) -> dict[str, Any]:
        try:
            if _agent_memory:
                count = _agent_memory.count()
            else:
                from backend.memory.sqlite_backend import SQLiteMemoryBackend
                mem = SQLiteMemoryBackend()
                count = mem.count()
            return {"ok": True, "memory_nodes": count, "session_uptime": "N/A"}
        except Exception as exc:
            return {"error": str(exc)}

    async def _reflect(args: dict[str, Any]) -> dict[str, Any]:
        topic = args.get("topic", "")
        try:
            if _agent_memory:
                recent = _agent_memory.list_recent(limit=20)
            else:
                from backend.memory.sqlite_backend import SQLiteMemoryBackend
                mem = SQLiteMemoryBackend()
                recent = mem.list_recent(limit=20)
            summary_text = "\n".join(f"[{n.get('node_type')}] {n.get('content','')[:200]}" for n in recent)
            reflection = (
                f"关于「{topic}」的反思：\n"
                f"近期相关记忆 {len(recent)} 条：\n{summary_text[:1000]}\n"
                "基于以上事实，给出诚实、有主见的反思，不要泛泛而谈。"
            )
            return {"ok": True, "reflection": reflection, "recent_count": len(recent)}
        except Exception as exc:
            return {"error": str(exc)}

    # Goals tool — will be wired when autonomy engine is passed via register_goals_tool
    async def _goals_stub(args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "message": "目标追踪尚未接入，请使用自治页面查看目标状态。"}

    tools = [
        ("filesystem_write", filesystem_write, "filesystem", {"path": "str", "content": "str"}),
        ("filesystem_read", filesystem_read, "filesystem", {"path": "str"}),
        ("filesystem_edit", filesystem_edit, "filesystem", {"path": "str", "old_string": "str", "new_string": "str"}),
        ("filesystem_delete", filesystem_delete, "filesystem", {"path": "str"}),
        ("shell_exec", shell_exec, "execution", {"command": "list[str] | str"}),
        ("code_search", code_search, "code", {"pattern": "str", "path": "str optional"}),
        ("list_files", list_files, "code", {"path": "str optional", "recursive": "bool optional"}),
        ("web_search", web_search, "web", {"query": "str"}),
        ("memory_search", _memory_search, "memory", {"query": "str"}),
        ("memory_recall", _memory_recall, "memory", {"limit": "int optional"}),
        ("system_status", _system_status, "runtime", {}),
        ("code_quality", code_quality, "code", {}),
        ("reflect", _reflect, "reflection", {"topic": "str optional"}),
        ("goals", _goals_stub, "planning", {}),
        ("skill_list", skill_list, "skills", {}),
    ]
    for name, fn, category, schema in tools:
        agent_loop.register_tool(name, fn, category=category, input_schema=schema)


def register_goals_tool(agent_loop: Any, autonomy: Any) -> None:
    """Replace the goals stub with a real implementation backed by the AutonomyEngine."""

    async def _goals(args: dict[str, Any]) -> dict[str, Any]:
        action = args.get("action", "list")
        try:
            if action == "list":
                goals = autonomy.state.get("goals", [])
                return {
                    "ok": True,
                    "goals": goals,
                    "run_count": autonomy.state.get("run_count", 0),
                    "last_run_at": autonomy.state.get("last_run_at"),
                }
            if action == "status":
                return {"ok": True, "status": autonomy.status()}
            if action == "guards":
                return {"ok": True, "guards": autonomy.guard_status()}
            return {"ok": False, "error": f"unknown action: {action}. Use list, status, or guards."}
        except Exception as exc:
            return {"error": str(exc)}

    # Override the stub registered in register_all
    agent_loop.register_tool(
        "goals", _goals, category="planning",
        input_schema={"action": "str optional (list|status|guards)"},
    )


def register_dispatcher_tools(agent_loop: Any, dispatcher: Any, tool_registry: Any) -> None:
    """Expose ToolRegistry entries to AgentLoop through the Dispatcher.

    This follows OpenClaw's runtime tool-set idea: the loop should discover tools
    from the active runtime instead of depending only on a hand-maintained list.
    Builtin AgentLoop tools keep precedence so their argument shape stays stable.
    """
    if not dispatcher or not tool_registry:
        return

    async def _dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return await dispatcher.dispatch(name, args or {})

    for item in tool_registry.describe():
        name = str(item.get("name") or "")
        if not name or name in agent_loop.tools:
            continue

        async def _tool(args: dict[str, Any], _name: str = name) -> dict[str, Any]:
            return await _dispatch(_name, args)

        agent_loop.register_tool(
            name,
            _tool,
            description=f"Runtime ToolRegistry tool: {item.get('callable') or name}",
            category="runtime",
        )
