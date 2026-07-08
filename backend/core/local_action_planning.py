"""Planning extractors for deterministic local actions."""

from __future__ import annotations

import re

from backend.core.code_request_signals import looks_like_static_intent_cleanup_request


def extract_fast_research_query(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    compact = re.sub(r"\s+", "", raw.lower())
    news_markers = (
        "资讯", "新闻", "速报", "热点", "最新消息", "今日热点",
        "news", "latest news", "headlines",
    )
    action_markers = (
        "查", "搜", "看", "挑", "帮", "整理", "总结", "讲下", "tell", "search",
        "summarize", "find",
    )
    has_news = any(marker in compact or marker in raw.lower() for marker in news_markers)
    has_action = any(marker in compact or marker in raw.lower() for marker in action_markers)
    if not (has_news and has_action):
        return ""
    return raw[:240]


def extract_project_check_request(text: str) -> dict[str, str] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)

    if looks_like_static_intent_cleanup_request(raw):
        return {"mode": "static_intent_cleanup", "purpose": "static_intent_cleanup"}

    check_markers = (
        "跑检查", "运行检查", "执行检查", "项目检查", "检查项目",
        "跑测试", "运行测试", "执行测试", "测试一下", "跑一下测试",
        "运行一下测试", "执行一下测试",
        "跑一遍测试", "跑全量测试", "完整测试", "全量测试",
        "后端测试", "跑后端测试", "运行后端测试", "执行后端测试",
        "后端验证", "跑后端验证", "运行后端验证", "执行后端验证",
        "后端检查", "跑后端检查", "运行后端检查", "执行后端检查",
        "检查后端", "验证后端", "看看后端", "看下后端", "看一下后端",
        "看看后端有没有问题", "看看后端现在有没有问题",
        "前端测试", "跑前端测试", "运行前端测试", "执行前端测试",
        "前端验证", "跑前端验证", "运行前端验证", "执行前端验证",
        "前端检查", "跑前端检查", "运行前端检查", "执行前端检查",
        "检查前端", "验证前端", "看看前端", "看下前端", "看一下前端",
        "前端构建", "跑前端构建", "运行前端构建", "执行前端构建",
        "跑构建", "运行构建", "构建检查", "build", "test suite",
        "run tests", "run check", "run checks",
    )
    actual_usage_validation_markers = (
        "实际去使用", "实际使用", "去使用下", "真用一遍", "实际用一遍",
        "跑起来看", "实际跑起来", "实际跑过", "跑过用过",
        "真实路径走一遍", "真实用一遍", "先用一遍",
    )
    product_review_markers = (
        "产品体检", "当前项目当成产品", "当成产品看", "产品看",
        "用户体感", "影响用户体感", "产品路径", "产品验收",
        "product review", "product audit", "product acceptance",
    )
    startup_check_markers = (
        "启动检查", "启动并检查", "检查冷小北本地应用", "本地应用启动",
        "启动契约", "启动门禁", "startup check", "startup gate",
    )
    core_path_markers = (
        "核心路径检查", "前后端核心路径", "前后端核心路径检查",
        "核心路径验证", "核心门禁", "core path", "core checks",
    )
    size_audit_markers = (
        "项目为什么会这么大", "项目为什么这么大", "项目这么大",
        "项目膨胀", "代码膨胀", "后端4w", "后端 4w", "后端四万",
        "后端4万", "后端 4 万", "后端四w", "5w多代码", "5万多代码",
        "多少行代码", "代码量", "代码行数", "line count", "loc",
    )
    if not any(marker in compact or marker in lowered for marker in check_markers):
        if _looks_like_size_audit_request(compact, lowered, size_audit_markers):
            return {"mode": "size", "purpose": "size_audit"}
        if any(marker in compact or marker in lowered for marker in startup_check_markers):
            return {"mode": "startup", "purpose": "startup_check"}
        if any(marker in compact or marker in lowered for marker in core_path_markers):
            return {"mode": "full", "purpose": "core_path"}
        if any(marker in compact or marker in lowered for marker in product_review_markers):
            return {"mode": "full", "purpose": "product_review"}
        if any(marker in compact or marker in lowered for marker in actual_usage_validation_markers):
            return {"mode": "full", "purpose": "usage_validation"}
        if _looks_like_test_usefulness_check(compact, lowered):
            return {"mode": "backend", "purpose": "test_usefulness"}
        return None

    if any(marker in compact or marker in lowered for marker in startup_check_markers):
        return {"mode": "startup", "purpose": "startup_check"}
    if any(marker in compact or marker in lowered for marker in core_path_markers):
        return {"mode": "full", "purpose": "core_path"}
    if any(marker in compact or marker in lowered for marker in (
        "全量", "完整", "全部", "项目检查", "检查项目", "run checks",
    )):
        return {"mode": "full"}
    if any(marker in compact or marker in lowered for marker in (
        "后端验证", "后端检查", "检查后端", "验证后端",
        "看看后端", "看下后端", "看一下后端",
    )):
        return {"mode": "backend"}
    if any(marker in compact or marker in lowered for marker in (
        "前端验证", "前端检查", "前端构建", "检查前端", "验证前端",
        "看看前端", "看下前端", "看一下前端",
    )):
        return {"mode": "frontend"}
    if any(marker in compact or marker in lowered for marker in (
        "前端", "frontend", "build", "构建",
    )):
        return {"mode": "frontend"}
    if any(marker in compact or marker in lowered for marker in (
        "后端", "backend", "pytest", "单测", "测试",
    )):
        result = {"mode": "backend"}
        if _looks_like_test_usefulness_check(compact, lowered):
            result["purpose"] = "test_usefulness"
        return result
    return {"mode": "full"}


def _looks_like_test_usefulness_check(compact: str, lowered: str) -> bool:
    has_test_subject = any(marker in compact or marker in lowered for marker in (
        "测试代码", "测试用例", "测试文件", "单测", "tests", "test code",
    ))
    asks_usefulness = any(marker in compact or marker in lowered for marker in (
        "还有用", "有用吗", "是否有用", "有没有用", "确认", "都还有用",
        "still useful", "still valid",
    ))
    return has_test_subject and asks_usefulness


def _looks_like_size_audit_request(
    compact: str,
    lowered: str,
    markers: tuple[str, ...],
) -> bool:
    if any(marker in compact for marker in ("让你", "结果你", "你越修越大")):
        return False
    return any(marker in compact or marker in lowered for marker in markers)


def extract_git_status_request(text: str) -> dict[str, str] | None:
    """Detect read-only git status / commit-scope questions."""
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)

    status_markers = (
        "git状态", "gitstatus", "代码状态", "当前代码状态", "现在代码状态",
        "仓库状态", "工作区状态", "看下git", "看看git", "看一下git",
        "看下代码状态", "看看代码状态", "看一下代码状态",
        "看下仓库", "看看仓库", "看一下仓库",
        "工作区干净吗", "工作区干净不", "工作区是干净的吗",
        "仓库干净吗", "仓库干净不", "代码干净吗",
    )
    commit_advice_markers = (
        "是否需要提交", "需不需要提交", "需要提交吗", "要不要提交",
        "该提交吗", "可以提交吗", "代码是否需要提交",
        "提交一次", "提交当前改动", "提交当前修改", "提交这些改动",
        "帮我提交一次", "帮我提交", "做一次提交",
    )

    if any(marker in compact or marker in lowered for marker in commit_advice_markers):
        return {"mode": "commit_advice"}
    if any(marker in compact or marker in lowered for marker in status_markers):
        return {"mode": "status"}
    return None


def extract_browser_action_request(text: str) -> dict[str, str] | None:
    raw = " ".join((text or "").strip().split())
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    has_browser = any(marker in compact or marker in lowered for marker in (
        "打开浏览器", "浏览器打开", "用浏览器", "在浏览器", "浏览器里",
        "open browser", "open the browser", "in browser", "with browser",
    ))
    if not has_browser:
        return None

    url_match = re.search(r"https?://[^\s，。]+", raw)
    if url_match and any(marker in compact or marker in lowered for marker in (
        "打开", "访问", "open", "goto", "go to",
    )):
        return {"tool": "browser_open", "url": url_match.group(0)}

    search_match = re.search(
        r"(?:搜索|搜一下|搜|查找|查一下|找一下|search(?: for)?|look up)\s*[:：]?\s*(?P<query>.+)$",
        raw,
        re.IGNORECASE,
    )
    if search_match:
        query = search_match.group("query").strip(" ：:，。")
    else:
        query = raw
        for marker in (
            "帮我", "请", "打开浏览器", "用浏览器", "在浏览器里", "在浏览器",
            "浏览器里", "浏览器", "搜索", "搜一下", "搜", "查一下", "查找",
            "open browser", "open the browser", "with browser", "in browser",
            "search for", "search", "look up",
        ):
            query = re.sub(re.escape(marker), " ", query, flags=re.IGNORECASE)
        query = " ".join(query.split()).strip(" ：:，。")

    if not query or query.startswith("http://") or query.startswith("https://"):
        return None
    return {"tool": "browser_search", "query": query[:240], "engine": "google"}


def extract_direct_shell_command(text: str) -> str | None:
    """Extract an explicit shell command from user text.

    The route is intentionally narrow: it handles "运行/执行/run <command>"
    and terminal-prefixed variants, then requires the remainder to look like a
    real shell command. Natural-language requests such as "运行一下测试" stay in
    the normal project-check path.
    """
    raw = (text or "").strip()
    if not raw:
        return None

    patterns = (
        r"^\s*(?:请|麻烦|帮我)?\s*"
        r"(?:运行一下|执行一下|跑一下|运行|执行|跑|run|execute)\s*"
        r"(?:这个|这条|命令)?\s*[:：]?\s*(?P<cmd>.+)$",
        r"^\s*(?:请|麻烦|帮我)?\s*"
        r"(?:在)?(?:终端|shell|terminal)(?:里|中)?\s*"
        r"(?:运行|执行|跑|run|execute)?\s*[:：]?\s*(?P<cmd>.+)$",
    )
    for pattern in patterns:
        match = re.match(pattern, raw, re.IGNORECASE | re.DOTALL)
        if not match:
            continue
        command = clean_direct_shell_command(match.group("cmd"))
        if command and looks_like_shell_command(command):
            return command
    return None


def clean_direct_shell_command(command: str) -> str:
    command = (command or "").strip()
    if command.startswith("```"):
        command = command.strip("`").strip()
        lines = command.splitlines()
        if lines and lines[0].strip().lower() in {"bash", "sh", "shell", "zsh"}:
            command = "\n".join(lines[1:]).strip()
    command = command.strip().strip("`").strip()
    if command.startswith("$ "):
        command = command[2:].strip()
    return command.rstrip("。；;").strip()


def looks_like_shell_command(command: str) -> bool:
    command = (command or "").strip()
    if not command:
        return False
    first = re.split(r"\s+", command, maxsplit=1)[0]
    first_base = first.rsplit("/", 1)[-1]
    known_commands = {
        "cat", "cd", "chmod", "cp", "curl", "date", "df", "du",
        "echo", "env", "find", "git", "grep", "head", "ls", "make",
        "mkdir", "node", "npm", "npx", "pnpm", "ps", "pwd", "python",
        "python3", "pytest", "rg", "sed", "tail", "tree", "uname",
        "uv", "uvicorn", "which", "yarn",
    }
    if first_base in known_commands:
        return True
    if first.startswith(("./", "../", "/", "~")):
        return True
    return bool(re.search(r"[./|&;<>()*$=\\-]", command))
