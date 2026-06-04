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

# Files that must never be read/written/deleted via agent tools
_PROTECTED_NAMES = {".env", ".env.local", ".env.production", ".env.development"}
_PROTECTED_SUFFIXES = (".key", ".pem", ".secret")


def _is_protected(path: Path) -> bool:
    """Check if a path is a protected file (secrets, env, keys)."""
    name = path.name
    if name in _PROTECTED_NAMES:
        return True
    if name.startswith(".env"):
        return True
    if any(name.endswith(suffix) for suffix in _PROTECTED_SUFFIXES):
        return True
    return False


async def filesystem_write(args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path", "")
    content = args.get("content", "")
    if not path:
        return {"error": "path required"}
    safe_path = _safe_path(path)
    if safe_path is None:
        return {"error": "unsafe path"}
    if _is_protected(safe_path):
        return {"error": f"refusing to write protected file: {path}"}
    safe_path.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(safe_path)}


async def filesystem_read(args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path", "")
    if not path:
        return {"error": "path required"}
    safe_path = _safe_path(path)
    if safe_path is None:
        return {"error": "unsafe path"}
    if _is_protected(safe_path):
        return {"error": f"refusing to read protected file: {path}"}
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
    if _is_protected(safe_path):
        return {"error": f"refusing to delete protected file: {path}"}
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

def register_all(commander: Any) -> None:
    """Register unique tools on the Commander.

    Standard tools (filesystem, shell, memory_search, etc.) are bridged from
    ToolRegistry via register_dispatcher_tools() to avoid duplication.
    Only tools that don't exist in ToolRegistry are registered here.
    """
    # Goals tool — will be overridden when autonomy engine is passed via register_goals_tool
    async def _goals_stub(args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "message": "目标追踪尚未接入，请使用自治页面查看目标状态。"}

    tools = [
        ("memory_recall", memory_recall, "memory",
         "回忆最近的对话记忆",
         {"limit": "int, 可选, 默认10"}),
        ("code_quality", code_quality, "code",
         "运行代码质量检查：编译、测试、缺失测试、大文件、反模式",
         {}),
        ("web_search", web_search, "web",
         "搜索互联网信息，返回搜索结果",
         {"query": "str, 搜索关键词"}),
        ("goals", _goals_stub, "planning",
         "查看或管理自主目标",
         {"action": "str, 可选: list/status/guards"}),
    ]
    for name, fn, category, desc, schema in tools:
        commander.register_tool(name, fn, description=desc, category=category, input_schema=schema)


def register_goals_tool(commander: Any, autonomy: Any) -> None:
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

    commander.register_tool(
        "goals", _goals, category="planning",
        input_schema={"action": "str optional (list|status|guards)"},
    )


def register_dispatcher_tools(commander: Any, dispatcher: Any, tool_registry: Any) -> None:
    """Expose ToolRegistry entries to Commander through the Dispatcher.

    The Commander discovers tools from the active runtime instead of depending
    only on a hand-maintained list.  Commander's own tools keep precedence so
    their argument shape stays stable.
    """
    if not dispatcher or not tool_registry:
        return

    # Tool descriptions and schemas for better LLM understanding
    TOOL_DOCS = {
        "shell_readonly": {
            "desc": "执行只读 shell 命令（不会修改文件），用于查询信息、运行检查等。示例：curl wttr.in/城市",
            "schema": {"command": "str, shell命令，如 'curl wttr.in/Zhengzhou'"},
        },
        "shell_exec": {
            "desc": "执行 shell 命令（可修改文件），用于运行测试、安装依赖等",
            "schema": {"command": "str, shell命令，如 'python3 -m pytest'"},
        },
        "filesystem_read": {
            "desc": "读取项目内文件内容，返回前5000字符",
            "schema": {"path": "str, 文件路径，如 'backend/core/commander.py'"},
        },
        "filesystem_write": {
            "desc": "写入文件（会覆盖已有内容），用于创建新文件",
            "schema": {"path": "str, 文件路径", "content": "str, 文件内容"},
        },
        "filesystem_edit": {
            "desc": "精确替换文件中的文本，用于修改已有文件（推荐用这个而不是 write）",
            "schema": {"path": "str, 文件路径", "old_string": "str, 要替换的原文", "new_string": "str, 替换后的内容"},
        },
        "code_search": {
            "desc": "在项目源码中搜索文本模式，返回匹配的文件和行号",
            "schema": {"pattern": "str, 搜索模式（支持正则）", "path": "str, 可选, 搜索目录"},
        },
        "list_files": {
            "desc": "列出项目内的文件和目录",
            "schema": {"path": "str, 可选, 目录路径", "recursive": "bool, 可选, 是否递归"},
        },
        "web_fetch": {
            "desc": "获取网页内容，返回HTML文本",
            "schema": {"url": "str, 网页URL"},
        },
        "browser": {
            "desc": "用本机默认浏览器打开 URL。用户明确说“打开浏览器/浏览器里搜”时优先使用。",
            "schema": {"url": "str, http(s) URL"},
        },
        "browser_open": {
            "desc": "用本机默认浏览器打开 URL，适合把搜索结果页或具体文章展示给用户。",
            "schema": {"url": "str, http(s) URL"},
        },
        "browser_search": {
            "desc": "用本机默认浏览器打开搜索结果页。用户要求打开浏览器搜索时必须调用。",
            "schema": {"query": "str, 搜索关键词", "engine": "str, 可选 google|bing|duckduckgo"},
        },
        "browser_fetch_text": {
            "desc": "用 Playwright 渲染网页后提取正文文本。仅在本地已安装 Playwright 时可用；动态网页可尝试。",
            "schema": {"url": "str, 网页URL", "selector": "str, 可选 CSS selector", "timeout_ms": "int, 可选"},
        },
        "memory_search": {
            "desc": "从长期记忆中搜索相关信息",
            "schema": {"query": "str, 搜索关键词", "limit": "int, 可选, 返回数量"},
        },
    }

    async def _dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return await dispatcher.dispatch(name, args or {})

    for item in tool_registry.describe():
        name = str(item.get("name") or "")
        if not name or name in commander.tools:
            continue

        async def _tool(args: dict[str, Any], _name: str = name) -> dict[str, Any]:
            return await _dispatch(_name, args)

        # Use custom description if available, otherwise fallback
        doc = TOOL_DOCS.get(name)
        if doc:
            desc = doc["desc"]
            schema = doc["schema"]
        else:
            desc = f"工具: {item.get('callable') or name}"
            schema = {}

        commander.register_tool(
            name,
            _tool,
            description=desc,
            category="runtime",
            input_schema=schema,
        )
