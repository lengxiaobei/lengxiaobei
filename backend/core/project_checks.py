"""Bounded project verification executor."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
import re


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]


async def run_project_check(
    plan: Any,
    execute_tool: ToolExecutor,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Run bounded project verification commands without entering the LLM loop."""
    mode = str(plan.args.get("mode") or "full")
    tool_calls: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []

    for label, command, timeout in project_check_commands(mode):
        args = {"command": command, "timeout": timeout, "label": label}
        result = await execute_tool("shell_exec", {
            "command": command,
            "timeout": timeout,
        })
        tool_calls.append({"name": "shell_exec", "args": args, "result": result})
        observations.append({"tool": "shell_exec", "args": args, "result": result})

    return format_project_check_reply(
        observations,
        purpose=str(plan.args.get("purpose") or ""),
    ), tool_calls, observations


def project_check_mode_for_files(files: list[str]) -> str:
    joined = "\n".join(files).lower()
    has_frontend = any(marker in joined for marker in (
        "frontend/",
        ".tsx",
        ".ts",
        ".jsx",
        ".js",
        ".css",
        ".html",
    ))
    has_backend = any(marker in joined for marker in (
        "backend/",
        ".py",
    ))
    if has_frontend and not has_backend:
        return "frontend"
    if has_backend and not has_frontend:
        return "backend"
    return "full"


def project_check_commands(mode: str) -> list[tuple[str, str, int]]:
    if mode == "size":
        return [(
            "项目体量统计",
            "\n".join([
                "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 - <<'PY'",
                "from pathlib import Path",
                "import subprocess",
                "files = subprocess.check_output(['git', 'ls-files'], text=True).splitlines()",
                "code_suffixes = {'.py', '.ts', '.tsx', '.js', '.jsx', '.css', '.html', '.md'}",
                "skip_parts = {'.venv', 'node_modules', 'dist', 'build', '__pycache__'}",
                "def usable(path):",
                "    p = Path(path)",
                "    return p.suffix in code_suffixes and not (set(p.parts) & skip_parts) and p.exists()",
                "def count(path):",
                "    try:",
                "        return len(Path(path).read_text(encoding='utf-8', errors='ignore').splitlines())",
                "    except OSError:",
                "        return 0",
                "rows = [(path, count(path)) for path in files if usable(path)]",
                "def total(predicate):",
                "    return sum(lines for path, lines in rows if predicate(path))",
                "print(f'TOTAL_TRACKED_CODE_LINES\\t{sum(lines for _, lines in rows)}')",
                "print(f'BACKEND_PY_LINES\\t{total(lambda p: p.startswith(\"backend/\") and p.endswith(\".py\"))}')",
                "print(f'BACKEND_TEST_PY_LINES\\t{total(lambda p: p.startswith(\"backend/tests/\") and p.endswith(\".py\"))}')",
                "print(f'BACKEND_APP_PY_LINES\\t{total(lambda p: p.startswith(\"backend/\") and not p.startswith(\"backend/tests/\") and p.endswith(\".py\"))}')",
                "print(f'FRONTEND_CODE_LINES\\t{total(lambda p: p.startswith(\"frontend/src/\"))}')",
                "print('LARGEST_BACKEND_FILES')",
                "for path, lines in sorted(",
                "    ((path, lines) for path, lines in rows if path.startswith('backend/') and path.endswith('.py')),",
                "    key=lambda item: item[1],",
                "    reverse=True,",
                ")[:8]:",
                "    print(f'{lines}\\t{path}')",
                "PY",
            ]),
            60,
        )]
    if mode == "startup":
        return [
            (
                "启动契约检查",
                "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests/test_dev_startup_contract.py -q",
                60,
            ),
            ("前端/构建检查", "cd frontend && npm run build", 120),
        ]
    if mode == "frontend":
        return [("前端/构建检查", "cd frontend && npm run build", 120)]
    if mode == "backend":
        return [(
            "后端测试",
            "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests --disable-warnings",
            180,
        )]
    return [
        ("前端/构建检查", "cd frontend && npm run build", 120),
        (
            "后端测试",
            "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests --disable-warnings",
            180,
        ),
    ]


def format_project_check_reply(
    observations: list[dict[str, Any]],
    *,
    purpose: str = "",
) -> str:
    if purpose == "size_audit":
        return format_size_audit_reply(observations)

    lines = ["项目检查完成："]
    failed = False
    passed = 0
    for obs in observations:
        args = obs.get("args") if isinstance(obs.get("args"), dict) else {}
        label = str(args.get("label") or args.get("command") or "检查")
        payload = _unwrap_tool_payload(obs.get("result"))
        if not isinstance(payload, dict):
            lines.append(f"- {label}：返回结果异常。")
            failed = True
            continue
        returncode = payload.get("returncode")
        stdout = str(payload.get("stdout") or "")
        stderr = str(payload.get("stderr") or "")
        summary = summarize_check_output(stdout, stderr)
        if returncode == 0:
            passed += 1
            lines.append(f"- {label}：通过。{summary}")
        else:
            failed = True
            code = "未知" if returncode is None else str(returncode)
            lines.append(f"- {label}：没通过，退出码 {code}。{summary}")
    if purpose == "test_usefulness":
        lines.append("")
        if failed:
            lines.append(
                "结论：这些测试仍然有用，因为它们能暴露当前回归；"
                "但这次没通过，不能拿它们当完成证明。"
            )
        else:
            lines.append(
                "结论：不能据此确认每个测试都还有必要；这次只能确认后端测试套件仍在跑、"
                "仍能作为回归门禁。要删测试，下一步必须按失败覆盖、重复断言和产品路径逐个审。"
            )
        return "\n".join(lines)

    if purpose == "usage_validation":
        if failed:
            lines.append("\n结论：这次已经实际跑过验证；有检查没过，不能按完成算。")
        else:
            lines.append(f"\n结论：这次已经实际跑过验证，{passed} 项检查都通过。")
        return "\n".join(lines)

    if purpose == "product_review":
        if failed:
            lines.append(
                "\n结论：这次产品体检先抓到可复现阻塞；按上面的失败项修，"
                "不要先编体验问题清单。"
            )
        else:
            lines.append(
                f"\n结论：这次产品体检先跑了真实门禁，{passed} 项检查都通过；"
                "自动检查没有抓到可复现阻塞，不能硬编 3 个问题。"
            )
        return "\n".join(lines)

    if purpose == "startup_check":
        if failed:
            lines.append("\n结论：启动检查发现可复现阻塞；先修失败项，再启动本地应用。")
        else:
            lines.append(f"\n结论：启动检查通过，{passed} 项启动/页面门禁都通过。")
        return "\n".join(lines)

    if purpose == "core_path":
        if failed:
            lines.append("\n结论：核心路径检查发现可复现失败；只按失败项继续修。")
        else:
            lines.append(f"\n结论：核心路径检查通过，{passed} 项前后端门禁都通过。")
        return "\n".join(lines)

    if failed:
        lines.append("\n有检查没过；先按上面的失败摘要处理。")
    elif len(observations) == 1:
        lines.append("\n结论：检查通过。")
    else:
        lines.append(f"\n结论：{passed} 项检查都通过。")
    return "\n".join(lines)


def format_size_audit_reply(observations: list[dict[str, Any]]) -> str:
    if not observations:
        return "项目体量检查没拿到结果；不能判断代码为什么大。"

    payload = _unwrap_tool_payload(observations[0].get("result"))
    if not isinstance(payload, dict):
        return "项目体量检查返回结果异常；不能判断代码为什么大。"
    returncode = payload.get("returncode")
    stdout = str(payload.get("stdout") or "")
    stderr = str(payload.get("stderr") or "")
    if returncode != 0:
        summary = summarize_check_output(stdout, stderr)
        return f"项目体量检查没跑通，退出码 {returncode}。{summary}"

    metrics, largest = _parse_size_audit_output(stdout)
    if not metrics:
        return "项目体量检查完成，但输出里没有可用行数统计。"

    total = metrics.get("TOTAL_TRACKED_CODE_LINES", 0)
    backend = metrics.get("BACKEND_PY_LINES", 0)
    backend_app = metrics.get("BACKEND_APP_PY_LINES", 0)
    backend_tests = metrics.get("BACKEND_TEST_PY_LINES", 0)
    frontend = metrics.get("FRONTEND_CODE_LINES", 0)
    test_ratio = (backend_tests / backend * 100) if backend else 0.0
    app_ratio = (backend_app / backend * 100) if backend else 0.0

    lines = [
        "我直接看了当前仓库的体量，不按泛泛经验猜：",
        f"- tracked 代码/文档行数约 {total:,} 行。",
        f"- 后端 Python 约 {backend:,} 行，其中业务/运行时代码约 {backend_app:,} 行，测试约 {backend_tests:,} 行。",
        f"- 后端里测试占比约 {test_ratio:.0f}%，非测试占比约 {app_ratio:.0f}%；前端 src 约 {frontend:,} 行。",
    ]
    if largest:
        lines.append("- 后端最大文件集中在：")
        for path, count in largest[:5]:
            lines.append(f"  {count:,} 行  {path}")
    lines.append("")
    if backend_tests and backend_tests >= backend_app * 0.8:
        lines.append(
            "判断：后端 4 万多行不一定异常，因为测试吃掉了很大一块；"
            "真正要审的是非测试大文件和重复测试，而不是直接按总行数砍。"
        )
    elif backend_app > 30000:
        lines.append(
            "判断：后端业务代码本身已经偏大，应该优先查大文件职责、重复路由和长期不用的执行分支。"
        )
    else:
        lines.append(
            "判断：当前更像是测试和运行时代码一起把总量抬高；先按最大文件和产品路径审，别按文件大小盲拆。"
        )
    return "\n".join(lines)


def _parse_size_audit_output(stdout: str) -> tuple[dict[str, int], list[tuple[str, int]]]:
    metrics: dict[str, int] = {}
    largest: list[tuple[str, int]] = []
    in_largest = False
    for line in stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        if raw == "LARGEST_BACKEND_FILES":
            in_largest = True
            continue
        parts = raw.split("\t", 1)
        if len(parts) != 2:
            continue
        key, value = parts
        if in_largest:
            try:
                largest.append((value, int(key)))
            except ValueError:
                continue
        else:
            try:
                metrics[key] = int(value)
            except ValueError:
                continue
    return metrics, largest


def summarize_check_output(stdout: str, stderr: str) -> str:
    combined = "\n".join(part for part in (stdout, stderr) if part).strip()
    if not combined:
        return "没有额外输出。"

    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    pytest_summary = next((
        line for line in reversed(lines)
        if " in " in line and (
            " passed" in line
            or " failed" in line
            or " error" in line
        )
    ), "")
    if pytest_summary:
        return pytest_summary[:240] + "。"

    patterns = (
        r"\d+\s+passed.*?\s+in\s+[0-9.]+s",
        r"\d+\s+failed.*",
        r"✓ built in [0-9.]+[a-z]+",
        r"✓\s+\d+\s+modules transformed",
    )
    found: list[str] = []
    for pattern in patterns:
        match = re.search(pattern, combined, re.IGNORECASE)
        if match:
            found.append(match.group(0).strip())
    if found:
        return "；".join(found[:3]) + "。"

    tail = "\n".join(line for line in combined.splitlines()[-6:] if line.strip())
    if not tail:
        return "有输出，但没有提取到摘要。"
    return "输出末尾：\n```text\n" + tail[-1200:] + "\n```"


def _unwrap_tool_payload(result: Any) -> Any:
    if isinstance(result, dict) and "result" in result:
        return result.get("result")
    return result
