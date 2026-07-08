"""Planning extractors for local files, pages, and desktop artifacts."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from backend.core.local_artifact_actions import recent_artifact_delete_targets
from backend.core.local_artifacts import (
    desktop_artifact_path,
    desktop_launcher_path,
    desktop_markdown_artifact_path,
    infer_html_artifact_kind,
    should_install_desktop_entry,
    should_open_html_artifact,
)
from backend.core.text_parsing import extract_labeled_line


def extract_recent_artifact_remove_request(
    text: str,
    session_context: str = "",
) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    remove_hit = any(marker in compact or marker in lowered for marker in (
        "删除", "删掉", "删了", "移除", "卸载", "清理掉", "不要了",
        "delete", "remove", "uninstall", "clean up",
    ))
    explicit = explicit_local_artifact_from_text(raw)
    if explicit and remove_hit:
        artifact_path = str(explicit.get("path") or "").strip()
        launcher_path = str(explicit.get("launcher_path") or "").strip()
        targets = recent_artifact_delete_targets(artifact_path, launcher_path)
        if not targets:
            return None
        return {
            "title": str(explicit.get("title") or "本地产物"),
            "kind": str(explicit.get("kind") or "generic"),
            "path": artifact_path,
            "launcher_path": launcher_path,
            "delete_targets": targets,
        }
    reference_hit = any(marker in compact or marker in lowered for marker in (
        "刚才", "上一个", "之前", "那个", "这个", "这份", "那份", "它", "页面",
        "文档", "文件",
        "小游戏", "游戏", "工具", "小工具", "本地产物", "桌面入口",
        "启动器", "快捷方式", "previous", "last one", "that tool",
    ))
    if not (remove_hit and reference_hit):
        return None

    recent = recent_local_artifact_from_context(session_context)
    if not recent:
        return None
    artifact_path = str(recent.get("path") or "").strip()
    launcher_path = str(recent.get("launcher_path") or "").strip()
    targets = recent_artifact_delete_targets(artifact_path, launcher_path)
    if not targets:
        return None
    return {
        "title": str(recent.get("title") or "最近的本地产物"),
        "kind": str(recent.get("kind") or "generic"),
        "path": artifact_path,
        "launcher_path": launcher_path,
        "delete_targets": targets,
    }


def explicit_local_artifact_from_text(text: str) -> dict[str, str] | None:
    raw = text or ""
    path = clean_explicit_artifact_path(
        extract_labeled_line(raw, "产物路径")
        or extract_labeled_line(raw, "路径")
    )
    launcher_path = clean_explicit_artifact_path(
        extract_labeled_line(raw, "桌面入口")
        or extract_labeled_line(raw, "启动入口")
    )
    if not path and not launcher_path:
        return None
    title = (
        extract_labeled_line(raw, "标题")
        or Path(path or launcher_path).stem.replace(" 启动", "")
        or "本地产物"
    )
    kind = extract_labeled_line(raw, "类型") or infer_html_artifact_kind(raw)
    return {
        "title": title[:120],
        "kind": kind[:80],
        "path": path,
        "launcher_path": launcher_path,
    }


def requested_local_output_path(text: str) -> str:
    raw = text or ""
    marker = (
        r"(?:保存到|保存为|保存成|放到|放在|导出到|输出到|"
        r"save\s+to|save\s+as|export\s+to|write\s+to)"
    )
    path_pattern = r"(?P<path>(?:file://|~/|/|\./|\.\./)[^\s，。；;!！?？]+)"
    match = re.search(fr"{marker}\s*[`'\"“”‘’]?{path_pattern}", raw, re.IGNORECASE)
    if not match:
        return ""
    return clean_explicit_artifact_path(match.group("path"))


def artifact_output_path_or_default(text: str, default_path: str, *, default_filename: str) -> str:
    requested = requested_local_output_path(text)
    if not requested:
        return default_path
    expanded = Path(requested).expanduser()
    if requested.endswith(("/", "\\")) or not expanded.suffix:
        return str(expanded / default_filename)
    return str(expanded)


def clean_explicit_artifact_path(value: str) -> str:
    text = str(value or "").strip().strip("`'\"“”‘’")
    if not text:
        return ""
    if text.startswith("file://"):
        text = text[7:]
    return text.strip()


def extract_recent_artifact_open_request(
    text: str,
    session_context: str = "",
) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    open_hit = any(marker in compact or marker in lowered for marker in (
        "打开", "启动", "运行", "再打开", "打开看看", "启动一下",
        "打开刚才", "启动刚才", "运行刚才", "open", "launch", "run it",
    ))
    wants_launcher = any(marker in compact or marker in lowered for marker in (
        "桌面入口", "启动器", "快捷方式", "桌面快捷方式",
        "打开目标：桌面入口", "desktop launcher", "desktop shortcut",
    ))
    explicit = explicit_local_artifact_from_text(raw)
    if explicit and open_hit:
        explicit_wants_launcher = (
            "打开目标：桌面入口" in raw
            or "打开这个桌面入口" in compact
            or "启动这个桌面入口" in compact
        )
        artifact_path = str(explicit.get("path") or "").strip()
        launcher_path = str(explicit.get("launcher_path") or "").strip()
        target_path = launcher_path if explicit_wants_launcher and launcher_path else artifact_path or launcher_path
        if not target_path:
            return None
        return {
            "title": str(explicit.get("title") or "本地产物"),
            "kind": str(explicit.get("kind") or "generic"),
            "path": artifact_path,
            "launcher_path": launcher_path,
            "target_path": target_path,
            "target_kind": "launcher" if target_path == launcher_path and launcher_path else str(explicit.get("kind") or "artifact"),
        }
    reference_hit = any(marker in compact or marker in lowered for marker in (
        "刚才", "上一个", "之前", "那个", "这个", "这份", "那份", "它", "页面",
        "文档", "文件", "本地产物", "桌面入口",
        "启动器", "快捷方式", "previous", "last one", "that tool",
    ))
    if not (open_hit and reference_hit):
        return None

    recent = recent_local_artifact_from_context(session_context)
    if not recent:
        return None
    artifact_path = str(recent.get("path") or "").strip()
    launcher_path = str(recent.get("launcher_path") or "").strip()
    target_path = launcher_path if wants_launcher and launcher_path else artifact_path
    if not target_path:
        return None
    return {
        "title": str(recent.get("title") or "最近的本地产物"),
        "kind": str(recent.get("kind") or "generic"),
        "path": artifact_path,
        "launcher_path": launcher_path,
        "target_path": target_path,
        "target_kind": "launcher" if target_path == launcher_path and launcher_path else str(recent.get("kind") or "artifact"),
    }


def extract_recent_artifact_install_request(
    text: str,
    session_context: str = "",
) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    install_hit = any(marker in compact or marker in lowered for marker in (
        "装桌面", "安装到桌面", "装到桌面", "放到桌面",
        "创建桌面入口", "生成桌面入口", "加个桌面入口", "弄个桌面入口",
        "建个桌面入口", "创建快捷方式", "生成快捷方式", "加个快捷方式",
        "弄个快捷方式", "做个快捷方式", "快捷启动",
        "install to desktop", "add desktop shortcut", "create desktop shortcut",
        "create shortcut", "desktop launcher",
    ))
    explicit = explicit_local_artifact_from_text(raw)
    if explicit and install_hit:
        artifact_path = str(explicit.get("path") or "").strip()
        if not artifact_path:
            return None
        title = str(explicit.get("title") or "本地产物")
        launcher_path = str(explicit.get("launcher_path") or "").strip() or desktop_launcher_path(title)
        open_after_install = any(marker in compact or marker in lowered for marker in (
            "打开", "启动", "运行", "我要玩", "玩一下",
            "open", "launch", "run it", "play",
        ))
        return {
            "title": title,
            "kind": str(explicit.get("kind") or "generic"),
            "path": artifact_path,
            "launcher_path": launcher_path,
            "open_after_install": open_after_install,
        }
    reference_hit = any(marker in compact or marker in lowered for marker in (
        "刚才", "上一个", "之前", "那个", "这个", "这份", "那份", "它", "页面",
        "文档", "文件",
        "小游戏", "游戏", "工具", "小工具", "本地产物", "网页",
        "previous", "last one", "that tool", "this page",
    ))
    if not (install_hit and reference_hit):
        return None

    recent = recent_local_artifact_from_context(session_context)
    if not recent:
        return None
    artifact_path = str(recent.get("path") or "").strip()
    if not artifact_path:
        return None
    title = str(recent.get("title") or "最近的本地产物")
    launcher_path = str(recent.get("launcher_path") or "").strip() or desktop_launcher_path(title)
    open_after_install = any(marker in compact or marker in lowered for marker in (
        "打开", "启动", "运行", "我要玩", "玩一下",
        "open", "launch", "run it", "play",
    ))
    return {
        "title": title,
        "kind": str(recent.get("kind") or "generic"),
        "path": artifact_path,
        "launcher_path": launcher_path,
        "open_after_install": open_after_install,
    }


def extract_recent_html_artifact_revision_request(
    text: str,
    session_context: str = "",
) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)

    if any(marker in compact for marker in (
        "这个项目", "项目里", "源码", "代码库", "重构项目", "改造项目",
        "后端", "前端项目", "数据库",
    )):
        return None

    mutation_hit = any(marker in compact or marker in lowered for marker in (
        "改", "调整", "换", "变成", "改成", "加", "增加", "补",
        "删", "删除", "优化", "更新", "继续", "再做", "快点", "慢点",
        "太快", "太慢", "难度", "颜色", "按钮", "布局", "样式", "标题",
        "change", "update", "modify", "faster", "slower", "color",
    ))
    reference_hit = any(marker in compact or marker in lowered for marker in (
        "刚才", "上一个", "之前", "那个", "这个", "它", "页面",
        "小游戏", "游戏", "工具", "小工具", "本地产物", "网页",
        "previous", "last one", "that tool", "this page",
    ))
    feedback_hit = looks_like_recent_artifact_feedback(raw)
    if not ((mutation_hit and reference_hit) or feedback_hit):
        return None

    recent = recent_local_artifact_from_context(session_context)
    if not recent:
        return None
    path = str(recent.get("path") or "").strip()
    if not path.lower().endswith((".html", ".htm")):
        return None
    open_after_create = (
        should_open_html_artifact(raw)
        or bool(recent.get("open_after_create"))
        or any(marker in compact for marker in ("看看", "预览", "再打开", "打开看看"))
    )
    return {
        "title": str(recent.get("title") or "冷小北小工具"),
        "kind": str(recent.get("kind") or infer_html_artifact_kind(raw)),
        "path": path,
        "open_after_create": open_after_create,
        "install_desktop_entry": should_install_desktop_entry(raw),
        "revision_of": path,
        "revision_request": raw[:1000],
    }


def looks_like_recent_artifact_feedback(text: str) -> bool:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    if not compact:
        return False
    return any(marker in compact or marker in lowered for marker in (
        "太快", "太慢", "太难", "太简单", "太丑", "不好看", "看不清",
        "有点丑", "丑了", "卡顿", "不流畅", "太小", "太大", "字太小",
        "颜色怪", "颜色不好", "蛇太快", "蛇太慢", "按钮太小",
        "too fast", "too slow", "too hard", "too easy", "ugly",
        "hard to read", "looks bad",
    ))


def recent_local_artifact_from_context(session_context: str) -> dict[str, Any] | None:
    for line in reversed((session_context or "").splitlines()):
        if "[recent_local_artifact]" not in line:
            continue
        payload = line.split("]", 1)[-1].strip()
        try:
            data = json.loads(payload)
        except Exception:
            continue
        if isinstance(data, dict) and data.get("intent") in {
            "local_html_artifact", "local_markdown_artifact",
        }:
            return data
    return None


def extract_local_html_artifact_request(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)

    action_hit = any(marker in compact for marker in (
        "做一个", "做个", "给我做", "帮我做", "写一个", "写个",
        "生成", "创建", "开发", "设计一个", "做成", "搞一个",
        "保存", "放到桌面", "装桌面",
    )) or bool(re.search(r"\b(?:make|create|build|generate|write|design)\b", lowered))
    target_hit = any(marker in compact or marker in lowered for marker in (
        "网页", "页面", "html", "小游戏", "游戏", "工具", "小工具",
        "单页", "web app", "timer", "snake", "pomodoro",
        "待办", "清单", "任务板", "便签", "记事", "计算器",
        "todo", "checklist", "notes", "notepad", "calculator",
    ))
    if not (action_hit and target_hit):
        return None

    # Avoid hijacking broad project/source-code requests. Those need code
    # search, edits and tests rather than a generated standalone page.
    if any(marker in compact for marker in (
        "这个项目", "项目里", "源码", "代码库", "重构项目", "改造项目",
        "后端", "前端项目", "数据库",
    )):
        return None

    title = extract_artifact_title(raw)
    kind = infer_html_artifact_kind(raw)
    open_after_create = should_open_html_artifact(raw)
    install_desktop_entry = should_install_desktop_entry(raw)
    path = artifact_output_path_or_default(raw, desktop_artifact_path(title), default_filename="index.html")
    return {
        "title": title,
        "kind": kind,
        "path": path,
        "open_after_create": open_after_create,
        "install_desktop_entry": install_desktop_entry,
    }


def extract_artifact_title(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    patterns = (
        r"(?:给我|帮我|麻烦)?(?:做一个|做个|写一个|写个|写一份|写份|生成一个|生成个|生成一份|创建一个|创建个|创建一份|整理一份|做一份|开发一个|设计一个)(?P<title>[^，。,.!！?\n]+)",
        r"(?:make|create|build|generate|write|design)\s+(?P<title>[^,.!?\n]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, cleaned, re.IGNORECASE)
        if not match:
            continue
        title = match.group("title")
        title = re.split(r"(?:保存|放到|放在|装到|并|然后|给我|我要|到桌面|on desktop|to desktop)", title, maxsplit=1)[0]
        title = title.strip(" ：:，,。.!！? 的")
        if title:
            return title[:40]

    lowered = cleaned.lower()
    if "贪吃蛇" in cleaned or "snake" in lowered:
        return "贪吃蛇小游戏"
    if "番茄钟" in cleaned or "pomodoro" in lowered or "timer" in lowered:
        return "番茄钟网页工具"
    if "待办" in cleaned or "任务清单" in cleaned or "todo" in lowered or "checklist" in lowered:
        return "待办清单小工具"
    if "计算器" in cleaned or "calculator" in lowered:
        return "计算器小工具"
    if "便签" in cleaned or "记事" in cleaned or "notepad" in lowered or "notes" in lowered:
        return "便签小工具"
    return "冷小北小工具"


def extract_local_markdown_artifact_request(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    action_hit = any(marker in compact for marker in (
        "写一份", "写份", "写一个", "写个", "生成一份", "生成一个",
        "创建一份", "整理一份", "做一份", "输出一份", "保存",
    )) or bool(re.search(r"\b(?:write|create|generate|draft|make)\b", lowered))
    target_hit = any(marker in compact or marker in lowered for marker in (
        "文档", "计划", "清单", "方案", "笔记", "说明", "报告",
        "markdown", ".md", "readme", "checklist", "plan", "doc",
    ))
    local_hit = any(marker in compact or marker in lowered for marker in (
        "桌面", "保存", "放到", "放在", "本地", "文件",
        "desktop", "local", "file",
    ))
    if not (action_hit and target_hit and local_hit):
        return None

    if any(marker in compact for marker in (
        "源码", "代码库", "改代码", "修代码", "重构项目", "后端", "前端项目",
    )):
        return None

    title = extract_artifact_title(raw)
    default_path = desktop_markdown_artifact_path(title)
    return {
        "title": title,
        "kind": "markdown",
        "path": artifact_output_path_or_default(raw, default_path, default_filename=Path(default_path).name),
        "open_after_create": should_open_html_artifact(raw),
    }
