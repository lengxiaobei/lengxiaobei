#!/usr/bin/env python3
"""Verify that the dev workbench stays reachable after startup returns."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _get(url: str) -> str:
    with urlopen(url, timeout=5) as res:  # nosec B310 - local dev URLs only.
        return res.read().decode("utf-8", errors="replace")


def _wait_for(url: str, label: str) -> None:
    last_error: Exception | None = None
    for _ in range(30):
        try:
            _get(url)
            return
        except (OSError, URLError) as exc:
            last_error = exc
            time.sleep(0.2)
    raise RuntimeError(f"{label} was not reachable at {url}: {last_error}")


def _assert_dev_workbench(frontend_url: str) -> None:
    """Check the served Vite modules still expose the product workbench."""
    workbench = _get(f"{frontend_url}/src/components/Chat/WorkbenchPanel.tsx")
    chat_page = _get(f"{frontend_url}/src/pages/ChatPage.tsx")
    required = (
        "冷小北工作台",
        "快速派活",
        "产品体检",
        "启动检查",
        "核心路径检查",
        "最近交付",
    )
    missing = [item for item in required if item not in workbench]
    if missing:
        raise RuntimeError(f"frontend workbench module is missing product labels: {missing}")

    served = "\n".join([workbench, chat_page])
    forbidden = (
        "task_contract",
        "task_assessment",
        "tool_call",
        "raw tool",
        "trace id",
    )
    leaked = [item for item in forbidden if item in served.lower()]
    if leaked:
        raise RuntimeError(f"frontend workbench module leaks internal labels: {leaked}")


def main() -> int:
    backend_port = _free_port()
    frontend_port = _free_port()
    while frontend_port == backend_port:
        frontend_port = _free_port()
    backend_url = f"http://127.0.0.1:{backend_port}"
    frontend_url = f"http://127.0.0.1:{frontend_port}"

    with tempfile.TemporaryDirectory(prefix="lxb-dev-runtime-") as tmp:
        state_dir = Path(tmp) / "state"
        log_dir = Path(tmp) / "logs"
        env = os.environ.copy()
        env.update(
            {
                "BACKEND_PORT": str(backend_port),
                "FRONTEND_PORT": str(frontend_port),
                "BACKEND_URL": backend_url,
                "FRONTEND_URL": frontend_url,
                "FRONTEND_PROXY_HEALTH_URL": f"{frontend_url}/api/health",
                "BACKEND_HEALTH_URL": f"{backend_url}/api/health",
                "VITE_API_BASE": backend_url,
                "VITE_WS_URL": f"ws://127.0.0.1:{backend_port}/ws",
                "BACKEND_CORS_ORIGINS": frontend_url,
                "STATE_DIR": str(state_dir),
                "LOG_DIR": str(log_dir),
            }
        )

        start = subprocess.run(
            ["bash", "scripts/dev_start.sh"],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        try:
            if start.returncode != 0:
                sys.stderr.write(start.stdout)
                sys.stderr.write(start.stderr)
                return start.returncode
            time.sleep(1)
            _wait_for(f"{backend_url}/api/health", "backend health")
            _wait_for(f"{frontend_url}/api/health", "frontend proxy health")
            html = _get(frontend_url)
            if "root" not in html:
                raise RuntimeError("frontend returned unexpected HTML")
            _assert_dev_workbench(frontend_url)
            print(f"dev runtime ok: {frontend_url} -> {backend_url}")
            return 0
        finally:
            subprocess.run(
                ["bash", "scripts/dev_stop.sh"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )


if __name__ == "__main__":
    raise SystemExit(main())
