"""Follow-up actions for existing local artifacts."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
import shlex
from typing import Any

from backend.core.local_artifacts import build_desktop_launcher, desktop_launcher_path


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]
UnwrapPayload = Callable[[Any], Any]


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
        return f"已打开「{title}」的{opened}。", tool_calls, observations

    error = ""
    if isinstance(payload, dict):
        error = str(payload.get("stderr") or payload.get("error") or payload.get("stdout") or "").strip()
    target_label = recent_artifact_display_label(target_kind, target_path)
    return (
        f"我尝试打开「{title}」，但没有成功。\n"
        f"- 目标：{target_label}\n"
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
