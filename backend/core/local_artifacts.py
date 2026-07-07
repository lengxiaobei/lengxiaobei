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
            f"- 没删掉：{', '.join(failures)}"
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
            "需要重新检查启动文件权限。"
        ), tool_calls, observations

    if not verify_ok:
        return (
            f"我把「{title}」的桌面入口写好了，但还没确认它可执行。"
            "需要重新检查启动文件权限。"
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
