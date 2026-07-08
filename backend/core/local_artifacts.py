"""Bounded local-artifact execution for the product task loop."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import json
from pathlib import Path
import re
import shlex
from typing import Any

from backend.core.local_artifact_templates import (
    build_local_html_artifact,
    build_local_markdown_artifact,
)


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
    verified = _tool_payload_succeeded(verify_payload)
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
        render_ok = _tool_payload_succeeded(render_payload)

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
        launcher_ok = _tool_payload_succeeded(launcher_payload)

    if verified and plan_args.get("open_after_create"):
        open_attempted = True
        open_obs = await call_tool("shell_exec", {
            "command": f"open {shlex.quote(path)}",
            "timeout": 10,
        })
        open_payload = unwrap_tool_payload(open_obs.get("result"))
        open_ok = _tool_payload_succeeded(open_payload)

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
        "文件已经写入，但读回验证没有通过。需要先重新读取文件确认内容。"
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
    verified = _tool_payload_succeeded(verify_payload)

    open_attempted = False
    open_ok = False
    if verified and plan_args.get("open_after_create"):
        open_attempted = True
        open_obs = await call_tool("shell_exec", {
            "command": f"open {shlex.quote(path)}",
            "timeout": 10,
        })
        open_payload = unwrap_tool_payload(open_obs.get("result"))
        open_ok = _tool_payload_succeeded(open_payload)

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


def _tool_payload_succeeded(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("ok") is False:
        return False
    if payload.get("error"):
        return False
    returncode = payload.get("returncode")
    if isinstance(returncode, int) and returncode != 0:
        return False
    status = str(payload.get("status") or "").lower()
    if status in {"error", "failed", "failure", "not_found", "unavailable"}:
        return False
    return True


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
