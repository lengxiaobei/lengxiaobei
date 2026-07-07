"""Bounded local-artifact execution for the product task loop."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import html
import json
from pathlib import Path
import re
import shlex
from typing import Any


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]
UnwrapPayload = Callable[[Any], Any]


async def run_local_html_artifact(
    text: str,
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Create, verify, preview, optionally install/open a local HTML artifact."""
    title = str(plan_args.get("title") or "冷小北小工具").strip()
    kind = str(plan_args.get("kind") or "generic").strip()
    path = str(plan_args.get("path") or desktop_artifact_path(title))
    html_doc = build_local_html_artifact(title, kind, text)
    is_revision = bool(plan_args.get("revision_of"))
    install_desktop_entry = bool(plan_args.get("install_desktop_entry"))

    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    async def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await execute_tool(name, args)
        tool_calls.append({"name": name, "args": args, "result": result})
        obs = {"tool": name, "args": args, "result": result}
        observations.append(obs)
        return obs

    await call_tool("filesystem_write", {
        "path": path,
        "content": html_doc,
        "create_parents": True,
    })
    verify_command = build_html_verify_command(path)
    verify_obs = await call_tool("shell_readonly", {
        "command": verify_command,
        "timeout": 20,
    })

    verify_payload = unwrap_tool_payload(verify_obs.get("result"))
    verified = (
        isinstance(verify_payload, dict)
        and int(verify_payload.get("returncode") or 0) == 0
    )
    render_attempted = False
    render_ok = False
    render_path = html_preview_path(path)
    if verified:
        render_attempted = True
        render_obs = await call_tool("browser_screenshot", {
            "url": file_url(path),
            "path": render_path,
            "timeout_ms": 12000,
        })
        render_payload = unwrap_tool_payload(render_obs.get("result"))
        render_ok = (
            isinstance(render_payload, dict)
            and bool(render_payload.get("ok", True))
            and not render_payload.get("error")
        )

    open_attempted = False
    open_ok = False
    launcher_attempted = False
    launcher_ok = False
    launcher_path = ""
    if verified and install_desktop_entry:
        launcher_attempted = True
        launcher_path = desktop_launcher_path(title)
        await call_tool("filesystem_write", {
            "path": launcher_path,
            "content": build_desktop_launcher(path),
            "create_parents": True,
        })
        launcher_obs = await call_tool("shell_exec", {
            "command": f"chmod +x {shlex.quote(launcher_path)}",
            "timeout": 10,
        })
        launcher_payload = unwrap_tool_payload(launcher_obs.get("result"))
        launcher_ok = (
            isinstance(launcher_payload, dict)
            and int(launcher_payload.get("returncode") or 0) == 0
        )

    if verified and plan_args.get("open_after_create"):
        open_attempted = True
        open_obs = await call_tool("shell_exec", {
            "command": f"open {shlex.quote(path)}",
            "timeout": 10,
        })
        open_payload = unwrap_tool_payload(open_obs.get("result"))
        open_ok = isinstance(open_payload, dict) and int(open_payload.get("returncode") or 0) == 0

    if verified:
        artifact_name = Path(path).parent.name or title
        location_label = f"桌面「{artifact_name}」"
        try:
            Path(path).relative_to(Path.home() / "Desktop")
        except ValueError:
            location_label = f"本机「{artifact_name}」"

        action = "改好了" if is_revision else "做好了"
        open_detail = "我也已经帮你打开。" if open_attempted and open_ok else ""
        if open_attempted and not open_ok:
            open_detail = "我尝试打开了，但系统没有成功弹出窗口。"

        launcher_detail = ""
        if launcher_attempted and launcher_ok:
            launcher_detail = "\n桌面入口也放好了，之后双击启动文件就能用。"
        elif launcher_attempted:
            launcher_detail = "\n我尝试生成桌面入口了，但系统权限步骤没有通过。"

        preview_detail = ""
        if render_attempted and render_ok:
            preview_detail = "\n我顺手做了预览检查，页面和预览截图都可以直接打开。"
        elif render_attempted:
            preview_detail = "\n文件已经写好，但预览检查没跑通，细节可以展开查看。"

        return (
            f"「{artifact_name}」{action}，放在{location_label}。{open_detail}"
            f"{launcher_detail}{preview_detail}"
        ), tool_calls, observations

    return (
        "文件已经写入，但读回验证没有通过。失败详情已保留在工具记录里。"
    ), tool_calls, observations


async def run_local_markdown_artifact(
    text: str,
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    title = str(plan_args.get("title") or "冷小北文档").strip()
    path = str(plan_args.get("path") or desktop_markdown_artifact_path(title))
    content = build_local_markdown_artifact(title, text)

    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    async def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await execute_tool(name, args)
        tool_calls.append({"name": name, "args": args, "result": result})
        obs = {"tool": name, "args": args, "result": result}
        observations.append(obs)
        return obs

    await call_tool("filesystem_write", {
        "path": path,
        "content": content,
        "create_parents": True,
    })
    verify_obs = await call_tool("shell_readonly", {
        "command": f"test -s {shlex.quote(path)}",
        "timeout": 10,
    })
    verify_payload = unwrap_tool_payload(verify_obs.get("result"))
    verified = (
        isinstance(verify_payload, dict)
        and int(verify_payload.get("returncode") or 0) == 0
    )

    open_attempted = False
    open_ok = False
    if verified and plan_args.get("open_after_create"):
        open_attempted = True
        open_obs = await call_tool("shell_exec", {
            "command": f"open {shlex.quote(path)}",
            "timeout": 10,
        })
        open_payload = unwrap_tool_payload(open_obs.get("result"))
        open_ok = isinstance(open_payload, dict) and int(open_payload.get("returncode") or 0) == 0

    if not verified:
        return "文档已经写入，但文件检查没有通过。失败详情可以展开查看。", tool_calls, observations

    doc_name = Path(path).name
    location_label = f"桌面「{Path(path).parent.name}」"
    try:
        Path(path).relative_to(Path.home() / "Desktop")
    except ValueError:
        location_label = f"本机「{Path(path).parent.name}」"
    open_detail = "我也已经帮你打开。" if open_attempted and open_ok else ""
    if open_attempted and not open_ok:
        open_detail = "我尝试打开了，但系统没有成功弹出窗口。"
    return (
        f"「{doc_name}」写好了，放在{location_label}。{open_detail}"
        "\n文档可以直接打开，也可以复制路径。"
    ), tool_calls, observations


async def run_open_recent_artifact(
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    title = str(plan_args.get("title") or "最近的本地产物").strip()
    target_path = str(plan_args.get("target_path") or plan_args.get("path") or "").strip()
    target_kind = str(plan_args.get("target_kind") or "artifact")
    if not target_path:
        return "我没找到最近可打开的本地产物。", [], []

    args = {"command": f"open {shlex.quote(target_path)}", "timeout": 10}
    result = await execute_tool("shell_exec", args)
    tool_calls = [{"name": "shell_exec", "args": args, "result": result}]
    observations = [{"tool": "shell_exec", "args": args, "result": result}]
    payload = unwrap_tool_payload(result)
    ok = isinstance(payload, dict) and int(payload.get("returncode") or 0) == 0
    if ok:
        opened = recent_artifact_display_label(target_kind, target_path)
        return (
            f"已打开「{title}」的{opened}。"
            "如果窗口没有弹到最前面，可以展开执行细节看看系统返回。"
        ), tool_calls, observations

    error = ""
    if isinstance(payload, dict):
        error = str(payload.get("stderr") or payload.get("error") or payload.get("stdout") or "").strip()
    return (
        f"我尝试打开「{title}」，但没有成功。\n"
        f"- 目标：{target_kind}\n"
        f"- 原因：{error or '系统没有返回更多错误信息'}"
    ), tool_calls, observations


async def run_remove_recent_artifact(
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    title = str(plan_args.get("title") or "最近的本地产物").strip()
    artifact_path = str(plan_args.get("path") or "").strip()
    launcher_path = str(plan_args.get("launcher_path") or "").strip()
    targets = [
        str(item)
        for item in (plan_args.get("delete_targets") or [])
        if str(item or "").strip()
    ]
    if not targets:
        return "我没找到最近可删除的本地产物。", [], []

    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    async def call_delete(path: str) -> dict[str, Any]:
        args = {"path": path}
        result = await execute_tool("filesystem_delete", args)
        tool_calls.append({"name": "filesystem_delete", "args": args, "result": result})
        obs = {"tool": "filesystem_delete", "args": args, "result": result}
        observations.append(obs)
        return obs

    for target in targets:
        await call_delete(target)

    failures: list[str] = []
    for obs in observations:
        payload = unwrap_tool_payload(obs.get("result"))
        ok = isinstance(payload, dict) and bool(payload.get("deleted", payload.get("ok", True)))
        if not ok:
            failures.append(str(obs.get("args", {}).get("path") or "未知路径"))

    removed = len(targets) - len(failures)
    if failures:
        return (
            f"「{title}」没有完全删干净。\n"
            f"- 已处理：{removed} 项\n"
            f"- 没删掉：{', '.join(failures)}\n\n"
            "详情已保留在处理记录里。"
        ), tool_calls, observations

    labels = recent_artifact_delete_labels(artifact_path, launcher_path, targets)
    return (
        f"「{title}」已经删好了，{labels}都清理掉了。"
        f"\n共清理 {removed} 项。"
    ), tool_calls, observations


async def run_install_recent_artifact(
    plan_args: dict[str, Any],
    *,
    execute_tool: ToolExecutor,
    unwrap_tool_payload: UnwrapPayload,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    title = str(plan_args.get("title") or "最近的本地产物").strip()
    artifact_path = str(plan_args.get("path") or "").strip()
    launcher_path = str(
        plan_args.get("launcher_path") or desktop_launcher_path(title)
    ).strip()
    if not artifact_path:
        return "我没找到最近可安装到桌面的本地产物。", [], []

    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    async def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await execute_tool(name, args)
        tool_calls.append({"name": name, "args": args, "result": result})
        obs = {"tool": name, "args": args, "result": result}
        observations.append(obs)
        return obs

    await call_tool("filesystem_write", {
        "path": launcher_path,
        "content": build_desktop_launcher(artifact_path),
        "create_parents": True,
    })
    chmod_obs = await call_tool("shell_exec", {
        "command": f"chmod +x {shlex.quote(launcher_path)}",
        "timeout": 10,
    })
    chmod_payload = unwrap_tool_payload(chmod_obs.get("result"))
    chmod_ok = isinstance(chmod_payload, dict) and int(chmod_payload.get("returncode") or 0) == 0

    verify_ok = False
    if chmod_ok:
        verify_obs = await call_tool("shell_readonly", {
            "command": (
                f"test -s {shlex.quote(launcher_path)} "
                f"&& test -x {shlex.quote(launcher_path)}"
            ),
            "timeout": 10,
        })
        verify_payload = unwrap_tool_payload(verify_obs.get("result"))
        verify_ok = (
            isinstance(verify_payload, dict)
            and int(verify_payload.get("returncode") or 0) == 0
        )

    open_ok = False
    if verify_ok and bool(plan_args.get("open_after_install")):
        open_obs = await call_tool("shell_exec", {
            "command": f"open {shlex.quote(artifact_path)}",
            "timeout": 10,
        })
        open_payload = unwrap_tool_payload(open_obs.get("result"))
        open_ok = isinstance(open_payload, dict) and int(open_payload.get("returncode") or 0) == 0

    if not chmod_ok:
        return (
            f"我把「{title}」的桌面入口写好了，但系统权限步骤没有通过。"
            "可以展开执行细节看原因。"
        ), tool_calls, observations

    if not verify_ok:
        return (
            f"我把「{title}」的桌面入口写好了，但还没确认它可执行。"
            "可以展开执行细节看原因。"
        ), tool_calls, observations

    open_detail = "我也已经帮你打开。" if open_ok else ""
    return (
        f"「{title}」的桌面入口装好了，之后双击桌面上的启动文件就能用。"
        f"{open_detail}"
    ), tool_calls, observations


def recent_artifact_display_label(kind: str, path: str = "") -> str:
    lowered_kind = str(kind or "").lower()
    suffix = Path(str(path or "")).suffix.lower()
    if lowered_kind == "launcher":
        return "桌面入口"
    if suffix in {".md", ".markdown"} or lowered_kind in {"markdown", "document", "doc"}:
        return "文档"
    if suffix in {".html", ".htm"}:
        return "本地页面"
    return "文件"


def recent_artifact_delete_labels(
    artifact_path: str,
    launcher_path: str,
    targets: list[str],
) -> str:
    labels: list[str] = []
    if artifact_path and any(str(target) in recent_artifact_delete_targets(artifact_path, "") for target in targets):
        labels.append(recent_artifact_display_label("artifact", artifact_path))
    if launcher_path and any(str(Path(launcher_path).expanduser()) == str(target) for target in targets):
        labels.append("桌面入口")
    if not labels:
        labels.append("相关文件")
    if len(labels) == 1:
        return labels[0]
    return "和".join(labels)


def recent_artifact_delete_targets(artifact_path: str, launcher_path: str = "") -> list[str]:
    targets: list[str] = []
    artifact_raw = str(artifact_path or "").strip()
    if artifact_raw:
        artifact = Path(artifact_raw).expanduser()
        artifact_root = Path.home() / "Desktop" / "lengxiaobei-artifacts"
        try:
            resolved = artifact.resolve(strict=False)
            resolved.relative_to(artifact_root.resolve(strict=False))
            targets.append(str(resolved.parent if resolved.name else resolved))
        except ValueError:
            targets.append(str(artifact))

    launcher_raw = str(launcher_path or "").strip()
    if launcher_raw:
        targets.append(str(Path(launcher_raw).expanduser()))

    unique: list[str] = []
    seen: set[str] = set()
    for target in targets:
        normalized = str(Path(target).expanduser())
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique.append(normalized)
    return unique


def infer_html_artifact_kind(text: str) -> str:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    if "贪吃蛇" in compact or "snake" in lowered:
        return "snake"
    if "番茄钟" in compact or "pomodoro" in lowered or "timer" in lowered:
        return "pomodoro"
    if "待办" in compact or "任务清单" in compact or "todo" in lowered or "checklist" in lowered:
        return "todo"
    if "计算器" in compact or "calculator" in lowered:
        return "calculator"
    if "便签" in compact or "记事" in compact or "notepad" in lowered or "notes" in lowered:
        return "notes"
    return "generic"


def should_open_html_artifact(text: str) -> bool:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return any(marker in compact or marker in lowered for marker in (
        "做好后打开", "做好之后打开", "做完打开", "生成后打开",
        "打开给我", "帮我打开", "直接打开", "我要玩", "装桌面",
        "安装使用", "open it", "open after", "launch it",
    ))


def should_install_desktop_entry(text: str) -> bool:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return any(marker in compact or marker in lowered for marker in (
        "装桌面", "安装到桌面", "装到桌面", "桌面快捷方式",
        "桌面入口", "快捷启动", "安装使用", "直接安装使用",
        "desktop shortcut", "install to desktop", "desktop launcher",
    ))


def should_direct_html_artifact(text: str) -> bool:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return (
        should_open_html_artifact(text)
        or should_install_desktop_entry(text)
        or any(marker in compact or marker in lowered for marker in (
            "保存到桌面", "保存到本地", "保存成文件", "保存为文件",
            "放到桌面", "放在桌面", "导出到桌面", "本地文件",
            "save to desktop", "save locally", "export to desktop",
        ))
    )


def should_direct_markdown_artifact(text: str) -> bool:
    lowered = (text or "").lower()
    compact = re.sub(r"\s+", "", lowered)
    return any(marker in compact or marker in lowered for marker in (
        "保存到桌面", "保存到本地", "保存成文件", "保存为文件",
        "放到桌面", "放在桌面", "导出到桌面", "本地文件",
        "save to desktop", "save locally", "export to desktop",
    ))


def desktop_artifact_path(title: str) -> str:
    slug = re.sub(
        r"[^\w\u4e00-\u9fff-]+",
        "-",
        (title or "冷小北小工具").strip(),
        flags=re.UNICODE,
    ).strip("-_") or "lengxiaobei-tool"
    return str(Path.home() / "Desktop" / "lengxiaobei-artifacts" / slug[:48] / "index.html")


def desktop_launcher_path(title: str) -> str:
    slug = re.sub(
        r"[^\w\u4e00-\u9fff-]+",
        "-",
        (title or "冷小北小工具").strip(),
        flags=re.UNICODE,
    ).strip("-_") or "lengxiaobei-tool"
    return str(Path.home() / "Desktop" / f"{slug[:32]} 启动.command")


def build_desktop_launcher(target_path: str) -> str:
    return (
        "#!/bin/zsh\n"
        "set -e\n"
        f"open {shlex.quote(str(Path(target_path).expanduser()))}\n"
    )


def desktop_markdown_artifact_path(title: str) -> str:
    slug = re.sub(
        r"[^\w\u4e00-\u9fff-]+",
        "-",
        (title or "冷小北文档").strip(),
        flags=re.UNICODE,
    ).strip("-_") or "lengxiaobei-doc"
    name = f"{slug[:48]}.md"
    return str(Path.home() / "Desktop" / "lengxiaobei-artifacts" / slug[:48] / name)


def html_preview_path(path: str) -> str:
    target = Path(path).expanduser()
    return str(target.with_name("preview.png"))


def file_url(path: str) -> str:
    return Path(path).expanduser().resolve().as_uri()


def build_html_verify_command(path: str) -> str:
    path_literal = json.dumps(path)
    return (
        "python3 - <<'PY'\n"
        "from pathlib import Path\n"
        f"path = Path({path_literal}).expanduser()\n"
        "text = path.read_text(encoding='utf-8')\n"
        "lower = text.lower()\n"
        "assert path.exists(), 'file missing'\n"
        "assert path.stat().st_size > 800, 'file too small'\n"
        "assert '<!doctype html' in lower or '<html' in lower, 'missing html root'\n"
        "assert '</html>' in lower, 'missing html close'\n"
        "print(f'ok: {path} ({path.stat().st_size} bytes)')\n"
        "PY"
    )


def build_local_markdown_artifact(title: str, user_text: str) -> str:
    safe_title = (title or "冷小北文档").strip()
    objective = re.sub(r"\s+", " ", (user_text or "").strip())
    if len(objective) > 220:
        objective = objective[:220].rstrip() + "..."
    return (
        f"# {safe_title}\n\n"
        "## 目标\n\n"
        f"{objective or safe_title}\n\n"
        "## 关键结论\n\n"
        "- 先交付一个可以落地使用的版本。\n"
        "- 后续根据使用反馈继续调整，而不是停留在空泛设计。\n"
        "- 每次修改都要留下可验证的结果。\n\n"
        "## 执行步骤\n\n"
        "1. 明确当前最小可用目标。\n"
        "2. 产出可打开、可检查、可继续修改的文件。\n"
        "3. 根据真实使用反馈补充下一轮任务。\n\n"
        "## 验收清单\n\n"
        "- [ ] 文件已保存到本地。\n"
        "- [ ] 内容能直接打开阅读。\n"
        "- [ ] 下一步行动清楚，不需要再猜。\n\n"
        "## 备注\n\n"
        "这份文档由冷小北根据当前对话自动生成，可继续让它修改、扩展或整理成正式版本。\n"
    )


def build_local_html_artifact(title: str, kind: str, user_text: str) -> str:
    safe_title = html.escape(title or "冷小北小工具")
    options = local_html_artifact_options(kind, user_text)
    if kind == "snake":
        return build_snake_html(safe_title, options)
    if kind == "pomodoro":
        return build_pomodoro_html(safe_title)
    if kind == "todo":
        return build_todo_html(safe_title)
    if kind == "calculator":
        return build_calculator_html(safe_title)
    if kind == "notes":
        return build_notes_html(safe_title)
    safe_request = html.escape((user_text or "").strip()[:240])
    return build_generic_tool_html(safe_title, safe_request)


def local_html_artifact_options(kind: str, user_text: str) -> dict[str, Any]:
    raw = user_text or ""
    lowered = raw.lower()
    compact = re.sub(r"\s+", "", lowered)
    options: dict[str, Any] = {}
    if kind == "snake":
        if any(marker in compact or marker in lowered for marker in (
            "太慢", "更快", "快点", "加速", "速度快", "困难", "难一点",
            "too slow", "faster", "harder",
        )):
            options["snake_speed_ms"] = 78
        elif any(marker in compact or marker in lowered for marker in (
            "太快", "慢点", "更慢", "速度慢", "简单",
            "too fast", "easy", "slower",
        )):
            options["snake_speed_ms"] = 155
        if any(marker in compact or marker in lowered for marker in (
            "难度", "档位", "速度选择", "速度按钮", "difficulty", "level",
        )):
            options["snake_difficulty_controls"] = True
        if any(marker in compact or marker in lowered for marker in (
            "太丑", "不好看", "有点丑", "好看点", "漂亮点", "高级点",
            "视觉", "样式", "美化", "ugly", "looks bad", "make it nicer",
        )):
            options["snake_polished"] = True
            options.setdefault("snake_head_color", "#14b8a6")
            options.setdefault("snake_body_color", "#99f6e4")
            options.setdefault("snake_food_color", "#f97316")
        palettes = {
            "蓝": ("#2563eb", "#93c5fd", "#f97316"),
            "紫": ("#7c3aed", "#c4b5fd", "#f43f5e"),
            "红": ("#dc2626", "#fca5a5", "#22c55e"),
            "黄": ("#ca8a04", "#fde68a", "#ef4444"),
            "黑": ("#111827", "#6b7280", "#ef4444"),
        }
        for marker, colors in palettes.items():
            if marker in compact:
                options["snake_head_color"], options["snake_body_color"], options["snake_food_color"] = colors
                break
    note = raw.strip()
    if note:
        options["revision_note"] = html.escape(note[:90])
    return options


def base_html_head(title: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>
    :root {{ color-scheme: light; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
    body {{ margin: 0; min-height: 100vh; background: #f6f7f9; color: #1f2933; display: grid; place-items: center; }}
    main {{ width: min(920px, calc(100vw - 32px)); }}
    .panel {{ background: #ffffff; border: 1px solid #d8dee6; border-radius: 8px; padding: 24px; box-shadow: 0 12px 32px rgba(31,41,51,.10); }}
    h1 {{ margin: 0 0 16px; font-size: 28px; line-height: 1.2; }}
    button {{ border: 1px solid #9aa7b2; background: #ffffff; color: #1f2933; border-radius: 6px; padding: 10px 14px; font-size: 15px; cursor: pointer; }}
    button.primary {{ background: #1d4ed8; border-color: #1d4ed8; color: white; }}
    button:active {{ transform: translateY(1px); }}
  </style>
</head>
"""


def build_pomodoro_html(title: str) -> str:
    return base_html_head(title) + f"""<body>
  <main>
    <section class="panel">
      <h1>{title}</h1>
      <div id="mode">专注</div>
      <div id="time" style="font-size:72px;font-weight:700;letter-spacing:0;margin:20px 0;">25:00</div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px;">
        <button class="primary" id="start">开始</button>
        <button id="pause">暂停</button>
        <button id="reset">重置</button>
        <button data-min="25">25 分钟</button>
        <button data-min="5">5 分钟</button>
        <button data-min="15">15 分钟</button>
      </div>
      <label style="display:block;margin-top:14px;color:#52616f;">任务</label>
      <input id="task" placeholder="这轮专注做什么？" style="width:100%;box-sizing:border-box;margin-top:8px;padding:12px;border:1px solid #c7d0d9;border-radius:6px;font-size:16px;" />
      <p id="done" style="min-height:24px;color:#0f766e;"></p>
    </section>
  </main>
  <script>
    let total = 25 * 60, left = total, timer = null;
    const time = document.querySelector('#time');
    const done = document.querySelector('#done');
    function paint() {{
      const m = String(Math.floor(left / 60)).padStart(2, '0');
      const s = String(left % 60).padStart(2, '0');
      time.textContent = `${{m}}:${{s}}`;
      document.title = `${{m}}:${{s}} - {title}`;
    }}
    function stop() {{ clearInterval(timer); timer = null; }}
    document.querySelector('#start').onclick = () => {{
      if (timer) return;
      done.textContent = '';
      timer = setInterval(() => {{
        left -= 1;
        if (left <= 0) {{ left = 0; stop(); done.textContent = '完成一轮，休息一下。'; }}
        paint();
      }}, 1000);
    }};
    document.querySelector('#pause').onclick = stop;
    document.querySelector('#reset').onclick = () => {{ stop(); left = total; done.textContent = ''; paint(); }};
    document.querySelectorAll('[data-min]').forEach(btn => btn.onclick = () => {{
      stop(); total = Number(btn.dataset.min) * 60; left = total; paint();
      document.querySelector('#mode').textContent = total === 5 * 60 ? '短休息' : '专注';
    }});
    paint();
  </script>
</body>
</html>
"""


def build_todo_html(title: str) -> str:
    return base_html_head(title) + f"""<body>
  <main>
    <section class="panel">
      <h1>{title}</h1>
      <p style="color:#52616f;margin-top:0;">输入待办，勾选完成，双击删除；数据只保存在本机浏览器。</p>
      <div style="display:grid;grid-template-columns:1fr auto;gap:10px;margin:18px 0;">
        <input id="task" placeholder="今天要做什么？" style="padding:12px;border:1px solid #c7d0d9;border-radius:6px;font-size:16px;" />
        <button class="primary" id="add">添加</button>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;">
        <button data-filter="all" class="primary">全部</button>
        <button data-filter="active">未完成</button>
        <button data-filter="done">已完成</button>
        <button id="clearDone">清掉已完成</button>
      </div>
      <ul id="list" style="list-style:none;padding:0;margin:0;display:grid;gap:8px;"></ul>
      <p id="summary" style="color:#52616f;min-height:22px;"></p>
    </section>
  </main>
  <script>
    const key = 'lengxiaobei-todo:{title}';
    const input = document.querySelector('#task');
    const list = document.querySelector('#list');
    const summary = document.querySelector('#summary');
    let filter = 'all';
    let items = JSON.parse(localStorage.getItem(key) || '[]');
    function save() {{ localStorage.setItem(key, JSON.stringify(items)); }}
    function paint() {{
      list.innerHTML = '';
      const visible = items.filter(item => filter === 'all' || (filter === 'done' ? item.done : !item.done));
      visible.forEach(item => {{
        const li = document.createElement('li');
        li.style.cssText = 'display:flex;align-items:center;gap:10px;padding:10px 12px;border:1px solid #d8dee6;border-radius:6px;background:#f8fafc;';
        const box = document.createElement('input');
        box.type = 'checkbox'; box.checked = item.done;
        box.onchange = () => {{ item.done = box.checked; save(); paint(); }};
        const text = document.createElement('span');
        text.textContent = item.text;
        text.style.cssText = item.done ? 'text-decoration:line-through;color:#7b8794;' : 'color:#1f2933;';
        li.append(box, text);
        li.ondblclick = () => {{ items = items.filter(x => x.id !== item.id); save(); paint(); }};
        list.append(li);
      }});
      const left = items.filter(item => !item.done).length;
      summary.textContent = items.length ? `剩余 ${{left}} 项 / 共 ${{items.length}} 项` : '还没有待办，先添加一条。';
    }}
    document.querySelector('#add').onclick = () => {{
      const value = input.value.trim();
      if (!value) return;
      items.unshift({{ id: Date.now() + Math.random(), text: value, done: false }});
      input.value = ''; save(); paint();
    }};
    input.addEventListener('keydown', e => {{ if (e.key === 'Enter') document.querySelector('#add').click(); }});
    document.querySelectorAll('[data-filter]').forEach(btn => btn.onclick = () => {{
      filter = btn.dataset.filter;
      document.querySelectorAll('[data-filter]').forEach(x => x.classList.toggle('primary', x === btn));
      paint();
    }});
    document.querySelector('#clearDone').onclick = () => {{ items = items.filter(item => !item.done); save(); paint(); }};
    paint();
  </script>
</body>
</html>
"""


def build_calculator_html(title: str) -> str:
    return base_html_head(title) + f"""<body>
  <main>
    <section class="panel" style="max-width:420px;margin:auto;">
      <h1>{title}</h1>
      <input id="display" value="0" readonly style="width:100%;box-sizing:border-box;margin:4px 0 14px;padding:14px;border:1px solid #c7d0d9;border-radius:6px;font-size:28px;text-align:right;" />
      <div id="keys" style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;"></div>
      <p id="hint" style="color:#52616f;min-height:22px;">支持键盘输入数字、运算符和回车。</p>
    </section>
  </main>
  <script>
    const display = document.querySelector('#display');
    const hint = document.querySelector('#hint');
    const keys = ['7','8','9','/','4','5','6','*','1','2','3','-','0','.','=','+','C','Backspace','(',')'];
    let expr = '';
    function show() {{ display.value = expr || '0'; }}
    function press(key) {{
      if (key === 'C') {{ expr = ''; hint.textContent = '已清空。'; show(); return; }}
      if (key === 'Backspace') {{ expr = expr.slice(0, -1); show(); return; }}
      if (key === '=') {{ calculate(); return; }}
      if (!/^[0-9.+\\-*/()]$/.test(key)) return;
      expr += key; show();
    }}
    function calculate() {{
      if (!expr) return;
      if (!/^[0-9.+\\-*/()\\s]+$/.test(expr)) {{ hint.textContent = '只支持数字和基础运算符。'; return; }}
      try {{
        const result = Function(`"use strict"; return (${{expr}})`)();
        if (!Number.isFinite(result)) throw new Error('bad result');
        expr = String(Math.round(result * 1e10) / 1e10);
        hint.textContent = '已计算。'; show();
      }} catch {{
        hint.textContent = '表达式不成立，改一下再算。';
      }}
    }}
    keys.forEach(key => {{
      const btn = document.createElement('button');
      btn.textContent = key === 'Backspace' ? '退格' : key;
      if (key === '=') btn.className = 'primary';
      btn.onclick = () => press(key);
      document.querySelector('#keys').append(btn);
    }});
    window.addEventListener('keydown', e => {{
      if (e.key === 'Enter') press('=');
      else if (e.key === 'Escape') press('C');
      else if (e.key === 'Backspace') press('Backspace');
      else press(e.key);
    }});
    show();
  </script>
</body>
</html>
"""


def build_notes_html(title: str) -> str:
    return base_html_head(title) + f"""<body>
  <main>
    <section class="panel">
      <h1>{title}</h1>
      <textarea id="note" placeholder="写点什么，内容会自动保存在本机浏览器。" style="width:100%;box-sizing:border-box;min-height:300px;padding:14px;border:1px solid #c7d0d9;border-radius:6px;font-size:16px;line-height:1.6;resize:vertical;"></textarea>
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:12px;">
        <button class="primary" id="copy">复制内容</button>
        <button id="clear">清空</button>
        <span id="state" style="color:#52616f;"></span>
      </div>
    </section>
  </main>
  <script>
    const key = 'lengxiaobei-notes:{title}';
    const note = document.querySelector('#note');
    const state = document.querySelector('#state');
    note.value = localStorage.getItem(key) || '';
    function mark(text) {{ state.textContent = text; }}
    note.addEventListener('input', () => {{
      localStorage.setItem(key, note.value);
      mark(`已自动保存 · ${{note.value.length}} 字`);
    }});
    document.querySelector('#copy').onclick = async () => {{
      await navigator.clipboard.writeText(note.value);
      mark('已复制。');
    }};
    document.querySelector('#clear').onclick = () => {{
      if (!confirm('清空这张便签？')) return;
      note.value = ''; localStorage.setItem(key, ''); mark('已清空。');
    }};
    mark(note.value ? `已加载 · ${{note.value.length}} 字` : '空白便签。');
  </script>
</body>
</html>
"""


def build_snake_html(title: str, options: dict[str, Any] | None = None) -> str:
    options = options or {}
    speed_ms = int(options.get("snake_speed_ms") or 115)
    head_color = str(options.get("snake_head_color") or "#22c55e")
    body_color = str(options.get("snake_body_color") or "#86efac")
    food_color = str(options.get("snake_food_color") or "#ef4444")
    polished = bool(options.get("snake_polished"))
    revision_note = str(options.get("revision_note") or "")
    note_html = (
        f'<p style="color:#52616f;margin:0 0 12px;">本版调整：{revision_note}</p>'
        if revision_note
        else ""
    )
    panel_style = (
        "background:linear-gradient(180deg,#ffffff,#eefdfa);"
        "border-color:#8dd7cf;box-shadow:0 18px 46px rgba(15,118,110,.18);"
        if polished
        else ""
    )
    canvas_style = (
        "box-shadow:0 16px 36px rgba(20,184,166,.25);"
        if polished
        else ""
    )
    difficulty_controls = ""
    difficulty_script = ""
    if options.get("snake_difficulty_controls"):
        difficulty_controls = """
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span style="color:#52616f;">难度</span>
          <button data-speed="155">简单</button>
          <button data-speed="115">标准</button>
          <button data-speed="78">困难</button>
        </div>"""
        difficulty_script = """
    document.querySelectorAll('[data-speed]').forEach(btn => btn.onclick = () => {
      tickMs = Number(btn.dataset.speed) || 115;
      clearInterval(tick);
      tick = setInterval(step, tickMs);
      state.textContent = `已切换到${btn.textContent}难度`;
      draw();
    });"""
    return base_html_head(title) + f"""<body>
  <main>
    <section class="panel" style="{panel_style}">
      <h1>{title}</h1>
      {note_html}
      <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:14px;">
        <strong>分数：<span id="score">0</span></strong>
        <button class="primary" id="restart">重新开始</button>
        <span style="color:#52616f;">方向键或 WASD 控制，空格暂停。</span>
        {difficulty_controls}
      </div>
      <canvas id="board" width="520" height="520" style="width:min(100%,520px);aspect-ratio:1;border:1px solid #c7d0d9;border-radius:8px;background:#111827;display:block;{canvas_style}"></canvas>
      <p id="state" style="min-height:24px;color:#b91c1c;"></p>
    </section>
  </main>
  <script>
    const canvas = document.querySelector('#board');
    const ctx = canvas.getContext('2d');
    const scoreEl = document.querySelector('#score');
    const state = document.querySelector('#state');
    const size = 26, cells = canvas.width / size;
    let snake, food, dir, nextDir, score, paused, dead, tick;
    let tickMs = {speed_ms};
    function reset() {{
      snake = [{{x: 9, y: 10}}, {{x: 8, y: 10}}, {{x: 7, y: 10}}];
      dir = {{x: 1, y: 0}}; nextDir = dir; score = 0; paused = false; dead = false;
      food = spawn(); scoreEl.textContent = score; state.textContent = '';
      clearInterval(tick); tick = setInterval(step, tickMs); draw();
    }}
    function spawn() {{
      let p;
      do {{ p = {{x: Math.floor(Math.random() * cells), y: Math.floor(Math.random() * cells)}}; }}
      while (snake.some(s => s.x === p.x && s.y === p.y));
      return p;
    }}
    function step() {{
      if (paused || dead) return;
      dir = nextDir;
      const head = {{x: snake[0].x + dir.x, y: snake[0].y + dir.y}};
      const hitWall = head.x < 0 || head.y < 0 || head.x >= cells || head.y >= cells;
      const hitSelf = snake.some(s => s.x === head.x && s.y === head.y);
      if (hitWall || hitSelf) {{ dead = true; state.textContent = '撞到了，点重新开始再来一局。'; draw(); return; }}
      snake.unshift(head);
      if (head.x === food.x && head.y === food.y) {{ score += 10; scoreEl.textContent = score; food = spawn(); }}
      else snake.pop();
      draw();
    }}
    function draw() {{
      ctx.fillStyle = '#111827'; ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = '{food_color}'; ctx.fillRect(food.x * size + 3, food.y * size + 3, size - 6, size - 6);
      snake.forEach((s, i) => {{
        ctx.fillStyle = i === 0 ? '{head_color}' : '{body_color}';
        ctx.fillRect(s.x * size + 2, s.y * size + 2, size - 4, size - 4);
      }});
      if (paused) {{ ctx.fillStyle = 'rgba(255,255,255,.9)'; ctx.font = '32px sans-serif'; ctx.fillText('暂停', 224, 268); }}
    }}
    function setDir(x, y) {{
      if (dir.x + x === 0 && dir.y + y === 0) return;
      nextDir = {{x, y}};
    }}
    window.addEventListener('keydown', e => {{
      if (['ArrowUp','w','W'].includes(e.key)) setDir(0, -1);
      if (['ArrowDown','s','S'].includes(e.key)) setDir(0, 1);
      if (['ArrowLeft','a','A'].includes(e.key)) setDir(-1, 0);
      if (['ArrowRight','d','D'].includes(e.key)) setDir(1, 0);
      if (e.code === 'Space') {{ paused = !paused; draw(); }}
    }});
    document.querySelector('#restart').onclick = reset;
    {difficulty_script}
    reset();
  </script>
</body>
</html>
"""


def build_generic_tool_html(title: str, request: str) -> str:
    return base_html_head(title) + f"""<body>
  <main>
    <section class="panel">
      <h1>{title}</h1>
      <p style="color:#52616f;margin-top:0;">{request or "这是一个本地单页工具，数据只保存在当前浏览器里。"}</p>
      <div style="display:grid;grid-template-columns:1fr auto;gap:10px;margin:18px 0;">
        <input id="item" placeholder="添加一条内容" style="padding:12px;border:1px solid #c7d0d9;border-radius:6px;font-size:16px;" />
        <button class="primary" id="add">添加</button>
      </div>
      <ul id="list" style="padding-left:20px;line-height:1.8;"></ul>
      <button id="clear">清空</button>
    </section>
  </main>
  <script>
    const key = 'lengxiaobei-tool:{title}';
    const input = document.querySelector('#item');
    const list = document.querySelector('#list');
    let items = JSON.parse(localStorage.getItem(key) || '[]');
    function save() {{ localStorage.setItem(key, JSON.stringify(items)); }}
    function paint() {{
      list.innerHTML = '';
      items.forEach((text, index) => {{
        const li = document.createElement('li');
        const label = document.createElement('label');
        const box = document.createElement('input');
        box.type = 'checkbox';
        label.append(box, ' ' + text);
        li.append(label);
        li.ondblclick = () => {{ items.splice(index, 1); save(); paint(); }};
        list.append(li);
      }});
    }}
    document.querySelector('#add').onclick = () => {{
      const value = input.value.trim();
      if (!value) return;
      items.push(value); input.value = ''; save(); paint();
    }};
    input.addEventListener('keydown', e => {{ if (e.key === 'Enter') document.querySelector('#add').click(); }});
    document.querySelector('#clear').onclick = () => {{ items = []; save(); paint(); }};
    paint();
  </script>
</body>
</html>
"""
