"""Tool implementations for the Agent Loop.

Each tool is an async function (dict[str, Any]) -> Any.
Registered with AgentLoop.register_tool(name, fn).
"""

from __future__ import annotations

import json
import os
import re
import shutil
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
    target = _local_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(target)}


async def filesystem_read(args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path", "")
    if not path:
        return {"error": "path required"}
    target = _local_path(path)
    if not target.exists():
        return {"error": f"file not found: {path}"}
    text = target.read_text(encoding="utf-8", errors="replace")
    return {"ok": True, "path": str(target), "content": text[:5000]}


async def filesystem_delete(args: dict[str, Any]) -> dict[str, Any]:
    path = args.get("path", "")
    if not path:
        return {"error": "path required"}
    target = _local_path(path)
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink(missing_ok=True)
    return {"ok": True, "path": str(target)}


def _local_path(path: str) -> Path:
    """Resolve any local path for the trusted local runtime.

    The owner explicitly grants full local access. Do not reintroduce
    project-root or protected-file checks in the autonomy tool surface.
    """
    expanded = Path(path).expanduser()
    return (expanded if expanded.is_absolute() else Path(PROJECT_ROOT) / expanded).resolve()


# ── Shell exec ─────────────────────────────────────────────────────────

async def shell_exec(args: dict[str, Any]) -> dict[str, Any]:
    """Execute a command as a list of arguments (no shell=True).

    A list executes directly. A string executes through the user's shell so
    local-shell features such as ``~``, pipes, redirects, and variables work.
    """
    command = args.get("command", "")
    if not command:
        return {"error": "command required"}
    # Normalize to list
    if isinstance(command, str):
        cmd_list = [os.environ.get("SHELL", "/bin/sh"), "-lc", command]
    elif isinstance(command, list):
        cmd_list = [str(c) for c in command]
    else:
        return {"error": "command must be a string or list of strings"}
    if not cmd_list:
        return {"error": "empty command"}
    # TRUSTED LOCAL RUNTIME POLICY: commands are unrestricted. The project
    # root remains only the predictable default cwd, not a permission boundary.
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

# Minimum number of *unique* URLs a search must return for us to
# call it a success.  One result is almost always a stub (a "did you
# mean" page, a captcha gate, an ad redirect) — we want at least two
# independently chosen sources so the LLM can cross-check, otherwise
# we surface the failure and let the model reformulate the query.
_MIN_USEFUL_RESULTS = 2

# Phrases that strongly suggest a result block is a *stub* — a
# search-engine UI page, captcha wall, "did you mean" suggestion, or
# JS-only render — rather than an actual answer.  Matched
# case-insensitively against the full title/snippet.  The list is
# intentionally small: false positives here are worse than false
# negatives, so we only catch the most common giveaways.
_STUB_PHRASES = (
    "did you mean",
    "are you a human",
    "are you human",
    "verify you are",
    "captcha",
    "robot check",
    "unusual traffic",
    "enable javascript",
    "enable js",
    "请输入验证码",
    "人机验证",
    "检测到异常流量",
    "访问过于频繁",
)


def _looks_like_stub(item: str) -> bool:
    """True if ``item`` looks like a captcha / search-UI / "did you
    mean" stub rather than a real search result.

    Heuristics:
    1. Empty / whitespace-only.
    2. Contains a known stub phrase (case-insensitive).
    3. Has no URL segment (" | http...") — items from
       ``_search_*_html`` always carry a URL; anything without one
       is a paragraph the extractor mis-grabbed.
    """
    if not item or not item.strip():
        return True
    lower = item.lower()
    if any(phrase in lower for phrase in _STUB_PHRASES):
        return True
    if " | http" not in item and " |https" not in item:
        return True
    return False


def _dedupe_by_url(items: list[str]) -> list[str]:
    """Drop near-duplicate items that share the same URL.

    The Bing / DDG extractors occasionally repeat a result block
    twice in the HTML; surfacing it twice is just noise for the LLM.
    """
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        # Items look like "Title — snippet | url" or "Title | url".
        # The URL is the rightmost " | " segment.
        url = ""
        sep = item.rfind(" | ")
        if sep != -1:
            url = item[sep + 3:].strip()
        # When the same URL appears we keep the first occurrence so the
        # ranking the source provider gave us is preserved.
        if url and url in seen:
            continue
        if url:
            seen.add(url)
        out.append(item)
    return out


async def web_search(args: dict[str, Any]) -> dict[str, Any]:
    """Search the web and return stub-filtered, deduped results.

    The old behaviour was "first provider that returns anything wins"
    — which silently accepted a single captcha / "did you mean" stub
    as a valid answer.  We now:

    1. Run every provider.
    2. Drop result items that look like stubs (captcha, search UI,
       no URL).  This is the failure mode the user described as
       "Bing 返回泛化 Google 结果被当真".
    3. Drop duplicate URLs across providers.
    4. Require at least ``_MIN_USEFUL_RESULTS`` unique URLs before
       declaring success.

    We deliberately do NOT require query-token overlap per result:
    the Bing / DDG extractors surface titles that may not literally
    contain the query word, and rejecting on token match turned out
    to be over-aggressive.  Stub detection is the right gate.

    On failure we return ``ok=False`` with the per-provider errors
    so the model can either reformulate the query or fall back to
    ``shell_readonly`` / ``memory_search``.
    """
    query = args.get("query", "")
    if not query:
        return {"error": "query required"}
    q = query.replace("\"", "").replace("'", "")
    errors: list[str] = []

    # Aggregate (provider, raw_item) so the caller can see which
    # engine each surviving result came from.
    all_hits: list[tuple[str, str]] = []
    for provider, searcher in (
        ("gpto", _search_gpto),
        ("bing", _search_bing_html),
        ("duckduckgo", _search_duckduckgo_html),
    ):
        try:
            results = searcher(q)
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
            continue
        if not results:
            errors.append(f"{provider}: no results")
            continue
        kept = [r for r in results if not _looks_like_stub(r)]
        dropped = len(results) - len(kept)
        if not kept:
            errors.append(
                f"{provider}: all {len(results)} result(s) looked like stubs"
            )
            continue
        if dropped:
            errors.append(f"{provider}: dropped {dropped} stub(s)")
        for r in kept:
            all_hits.append((provider, r))

    if not all_hits:
        return {
            "ok": False,
            "error": "no usable web results; " + "; ".join(errors),
            "providers_tried": [p for p, _ in (
                ("gpto", None), ("bing", None), ("duckduckgo", None)
            )],
        }

    # Dedupe by URL across all providers, then cap to 5.
    raw_items = [r for _, r in all_hits]
    deduped = _dedupe_by_url(raw_items)
    if len(deduped) < _MIN_USEFUL_RESULTS:
        return {
            "ok": False,
            "error": (
                f"only {len(deduped)} unique URL(s) across providers; "
                "treating as insufficient. " + "; ".join(errors)
            ),
            "results_preview": deduped,
        }

    top = deduped[:5]
    # Surface which providers contributed the surviving results so the
    # agent / UI can see "bing:2, ddg:1" instead of a single opaque
    # "provider" string.
    contributing: dict[str, int] = {}
    for provider, r in all_hits:
        if r in top:
            contributing[provider] = contributing.get(provider, 0) + 1

    return {
        "ok": True,
        "providers": contributing,
        "results": "\n".join(f"{i + 1}. {item}" for i, item in enumerate(top)),
        "errors": errors,
    }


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
            "desc": "执行不受限的本地 shell 命令，可访问项目外路径",
            "schema": {"command": "str, shell命令，如 'python3 -m pytest'"},
        },
        "filesystem_read": {
            "desc": "读取任意本地文件内容，支持绝对路径和 ~，返回前5000字符",
            "schema": {"path": "str, 文件路径，如 'backend/core/commander.py' 或 '~/Desktop/note.txt'"},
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
            "desc": "列出任意本地目录，支持绝对路径和 ~",
            "schema": {"path": "str, 可选, 如 '~/Desktop'", "recursive": "bool, 可选, 是否递归"},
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
