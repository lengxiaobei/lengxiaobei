"""Desktop document reading and assessment helpers."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any


DESKTOP_DOC_EXTENSIONS = {
    ".md", ".markdown", ".txt", ".text", ".json", ".yaml", ".yml", ".csv", ".log",
}

LOCAL_FILE_READ_EXTENSIONS = DESKTOP_DOC_EXTENSIONS | {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".htm", ".toml", ".sh",
}


async def run_desktop_doc_assessment(
    text: str,
    plan_args: dict[str, Any],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Read recent Desktop text documents and judge whether they help."""
    root, reports, skipped, tool_calls, observations = collect_desktop_doc_assessments(
        plan_args,
        text,
    )
    return format_desktop_doc_assessment(root, reports, skipped), tool_calls, observations


def collect_desktop_doc_assessments(
    plan_args: dict[str, Any],
    text: str,
) -> tuple[Path, list[dict[str, Any]], list[dict[str, str]], list[dict[str, Any]], list[dict[str, Any]]]:
    root = Path(str(plan_args.get("root") or Path.home() / "Desktop")).expanduser()
    limit = int(plan_args.get("limit") or 6)
    explicit_paths = [
        Path(str(item)).expanduser()
        for item in plan_args.get("paths", [])
        if str(item).strip()
    ]
    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    def record(name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        tool_calls.append({"name": name, "args": args, "result": result})
        observations.append({"tool": name, "args": args, "result": result})

    candidates, skipped = desktop_doc_candidates(root, explicit_paths, limit=limit)
    record("desktop_doc_scan", {
        "root": str(root),
        "paths": [str(path) for path in explicit_paths],
        "limit": limit,
    }, {
        "ok": True,
        "count": len(candidates),
        "skipped": skipped[:12],
    })

    reports: list[dict[str, Any]] = []
    for path in candidates:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")[:20000]
            record("filesystem_read", {"path": str(path), "limit": 20000}, {
                "ok": True,
                "path": str(path),
                "chars": len(content),
            })
        except Exception as exc:  # noqa: BLE001
            record("filesystem_read", {"path": str(path), "limit": 20000}, {
                "ok": False,
                "path": str(path),
                "error": str(exc),
            })
            skipped.append({"path": str(path), "reason": f"读取失败：{exc}"})
            continue
        reports.append(assess_desktop_doc(path, content, text))

    return root, reports, skipped, tool_calls, observations


def extract_desktop_doc_assessment_request(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    desktop_hit = any(marker in compact or marker in lowered for marker in (
        "桌面", "desktop", "~/desktop", "/desktop",
    ))
    doc_hit = any(marker in compact or marker in lowered for marker in (
        "文档", "文件", "资料", "笔记", ".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".log",
        "document", "docs", "file", "note",
    ))
    assess_hit = any(marker in compact or marker in lowered for marker in (
        "有用", "有没有用", "能用", "参考", "帮不帮", "看看", "看下", "阅读", "分析", "评估",
        "useful", "review", "assess", "read",
    ))
    if not (desktop_hit and doc_hit and assess_hit):
        return None
    return {
        "root": str(Path.home() / "Desktop"),
        "paths": [str(path) for path in extract_desktop_doc_paths(raw)],
        "limit": 6,
    }


def extract_desktop_doc_paths(text: str) -> list[Path]:
    pattern = re.compile(
        r"(?P<path>(?:~|/Users/[^\s，。；;]+|/[^\s，。；;]+)"
        r"[^\n，。；;]*?"
        r"(?:\.md|\.markdown|\.txt|\.text|\.json|\.yaml|\.yml|\.csv|\.log))",
        re.IGNORECASE,
    )
    paths: list[Path] = []
    seen: set[str] = set()
    for match in pattern.finditer(text or ""):
        raw = match.group("path").strip().strip("`'\"“”‘’")
        if not raw:
            continue
        key = raw.lower()
        if key in seen:
            continue
        seen.add(key)
        paths.append(Path(raw))
    return paths


def extract_local_file_read_request(text: str) -> dict[str, str] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    read_hit = any(marker in compact or marker in lowered for marker in (
        "看下", "看看", "看一下", "读取", "读一下", "打开文件", "文件内容",
        "总结文件", "总结一下", "阅读", "read", "show", "summarize", "open file",
    ))
    if not read_hit:
        return None
    task_hit = any(marker in compact or marker in lowered for marker in (
        "拆成任务", "拆任务", "转成任务", "生成任务", "任务草案", "action plan", "task plan",
    ))
    if task_hit:
        return None

    path = extract_explicit_local_file_path(raw)
    if path is None:
        path = extract_desktop_named_file(raw)
    if path is None:
        return None
    return {"path": str(path), "label": path.name}


def extract_explicit_local_file_path(text: str) -> Path | None:
    ext_pattern = "|".join(
        re.escape(ext)
        for ext in sorted(LOCAL_FILE_READ_EXTENSIONS, key=len, reverse=True)
    )
    pattern = re.compile(
        rf"(?P<path>(?:~?/[^\s，。；;`'\"“”‘’]+|"
        rf"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+|"
        rf"[A-Za-z0-9_.-]+)(?:{ext_pattern}))",
        re.IGNORECASE,
    )
    match = pattern.search(text or "")
    if not match:
        return None
    raw_path = match.group("path").strip().strip("`'\"“”‘’")
    if not raw_path:
        return None
    return Path(raw_path).expanduser()


def extract_desktop_named_file(text: str) -> Path | None:
    raw = text or ""
    lowered = raw.lower()
    markers = ("桌面", "desktop")
    marker_positions = [lowered.rfind(marker) for marker in markers]
    marker_positions = [pos for pos in marker_positions if pos >= 0]
    if not marker_positions:
        return None
    tail = raw[max(marker_positions):]
    tail = re.sub(
        r"^(?:desktop|桌面)(?:上的|上|里|里面|中|的|/|\\|:|：|\s)+",
        "",
        tail,
        flags=re.IGNORECASE,
    ).strip()
    ext_pattern = "|".join(
        re.escape(ext.lstrip("."))
        for ext in sorted(LOCAL_FILE_READ_EXTENSIONS, key=len, reverse=True)
    )
    match = re.search(
        rf"(?P<name>[\w\u4e00-\u9fff][\w\u4e00-\u9fff ._\-()（）]{{0,120}}\.(?:{ext_pattern}))",
        tail,
        re.IGNORECASE,
    )
    if not match:
        return None
    name = match.group("name").strip().strip("`'\"“”‘’")
    if not name or "/" in name or "\\" in name:
        return None
    return Path.home() / "Desktop" / name


def desktop_doc_candidates(
    root: Path,
    explicit_paths: list[Path],
    *,
    limit: int = 6,
) -> tuple[list[Path], list[dict[str, str]]]:
    skipped: list[dict[str, str]] = []
    candidates: list[Path] = []
    seen: set[Path] = set()

    def add_candidate(path: Path) -> None:
        try:
            resolved = path.expanduser().resolve()
        except Exception:  # noqa: BLE001
            resolved = path.expanduser()
        if resolved in seen:
            return
        seen.add(resolved)
        if not resolved.exists():
            skipped.append({"path": str(resolved), "reason": "文件不存在"})
            return
        if not resolved.is_file():
            skipped.append({"path": str(resolved), "reason": "不是文件"})
            return
        if resolved.suffix.lower() not in DESKTOP_DOC_EXTENSIONS:
            skipped.append({"path": str(resolved), "reason": "暂不支持该格式"})
            return
        try:
            if resolved.stat().st_size > 2_000_000:
                skipped.append({"path": str(resolved), "reason": "文件超过 2MB，先跳过"})
                return
        except OSError:
            skipped.append({"path": str(resolved), "reason": "无法读取文件大小"})
            return
        candidates.append(resolved)

    if explicit_paths:
        for path in explicit_paths:
            add_candidate(path)
        return candidates[:limit], skipped

    if not root.exists():
        skipped.append({"path": str(root), "reason": "桌面目录不存在"})
        return [], skipped

    scanned: list[Path] = []
    try:
        for path in root.rglob("*"):
            parts = set(path.parts)
            if any(part.startswith(".") for part in path.parts if part != str(path.anchor)):
                continue
            if parts.intersection({"node_modules", ".git", ".venv", "__pycache__"}):
                continue
            if path.is_file() and path.suffix.lower() in DESKTOP_DOC_EXTENSIONS:
                scanned.append(path)
    except Exception as exc:  # noqa: BLE001
        skipped.append({"path": str(root), "reason": f"扫描失败：{exc}"})
        return [], skipped

    scanned.sort(key=lambda item: item.stat().st_mtime if item.exists() else 0, reverse=True)
    for path in scanned[: max(limit * 4, limit)]:
        add_candidate(path)
        if len(candidates) >= limit:
            break
    return candidates, skipped


def assess_desktop_doc(path: Path, content: str, query: str) -> dict[str, Any]:
    haystack = f"{path.name}\n{content}".lower()
    keyword_groups = {
        "产品目标": ("冷小北", "lengxiaobei", "第二大脑", "桌面智能体", "智能体", "agent", "产品", "用户"),
        "架构实现": ("架构", "commander", "autonomy", "microtask", "后端", "前端", "api", "工具", "filesystem"),
        "闭环验证": ("测试", "pytest", "验收", "验证", "闭环", "回归", "smoke", "check"),
        "取舍清理": ("删除", "砍掉", "无用", "重构", "简化", "债", "清理", "stalled"),
        "参考对象": ("hermes", "openclaw", "openhuman", "抖音", "小鱼", "claude", "mcp"),
    }
    hits: list[str] = []
    groups: list[str] = []
    for group, keywords in keyword_groups.items():
        group_hits = [kw for kw in keywords if kw.lower() in haystack]
        if group_hits:
            groups.append(group)
            hits.extend(group_hits[:3])

    score = len(groups) * 2 + min(len(hits), 6)
    if score >= 8:
        level = "高"
        verdict = "有直接参考价值"
    elif score >= 4:
        level = "中"
        verdict = "有局部参考价值"
    else:
        level = "低"
        verdict = "暂时只能当背景材料"

    actions: list[str] = []
    if "闭环验证" in groups:
        actions.append("把里面的验收条件转成 pytest 或前端 smoke。")
    if "取舍清理" in groups:
        actions.append("抽出一份删除/保留清单，先砍无入口、无测试、无调用的代码。")
    if "架构实现" in groups:
        actions.append("拆成 1-2 个可验证本地任务，不再一次性大改。")
    if "产品目标" in groups:
        actions.append("把用户能看懂的交互文案和入口排到前面。")
    if not actions:
        actions.append("先只提取 3 条可执行结论，别直接改代码。")

    return {
        "path": str(path),
        "name": path.name,
        "chars": len(content),
        "level": level,
        "verdict": verdict,
        "groups": groups,
        "hits": hits[:8],
        "actions": actions[:3],
    }


def format_desktop_doc_assessment(
    root: Path,
    reports: list[dict[str, Any]],
    skipped: list[dict[str, str]],
) -> str:
    if not reports:
        skipped_line = ""
        if skipped:
            skipped_line = "\n\n我确实扫到了路径，但没读入：\n" + "\n".join(
                f"- {Path(item.get('path', '')).name or item.get('path', '')}：{item.get('reason', '未知原因')}"
                for item in skipped[:5]
            )
        return (
            f"我去桌面扫了一遍（{root}），没有找到可直接读取的文本类文档。"
            "我不会假装看过 PDF/DOCX；现在只读 md/txt/json/yaml/csv/log。"
            f"{skipped_line}\n\n"
            "下一步你给我一个具体路径，或者把文档另存成 md/txt，我就能继续判断。"
        )

    high_count = sum(1 for item in reports if item["level"] == "高")
    medium_count = sum(1 for item in reports if item["level"] == "中")
    lines = [
        f"我看了桌面上的 {len(reports)} 份可读文档。结论：{high_count} 份高价值，{medium_count} 份中等价值。",
        "",
    ]
    for index, item in enumerate(reports, 1):
        hit_text = "、".join(item["hits"]) if item["hits"] else "没有明显命中冷小北相关关键词"
        group_text = "、".join(item["groups"]) if item["groups"] else "背景材料"
        lines.extend([
            f"{index}. {item['name']}",
            f"   判断：{item['level']}，{item['verdict']}。",
            f"   原因：命中 {group_text}；关键词：{hit_text}。",
            f"   可转任务：{item['actions'][0]}",
        ])

    if skipped:
        lines.extend(["", "没读的："])
        for item in skipped[:5]:
            lines.append(f"- {Path(item.get('path', '')).name or item.get('path', '')}：{item.get('reason', '未知原因')}")

    lines.extend([
        "",
        "下一步建议：先拿高价值文档里的第一条可转任务做一个小闭环，必须能在前台看到结果、能验证、能回退。",
    ])
    return "\n".join(lines)
