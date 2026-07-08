"""Browser automation boundary.

Provides optional Playwright-backed browsing. When browser dependencies are
missing, the tool returns a clear error instead of a silent placeholder.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.parse
import webbrowser
from typing import Any


def open_url(url: str) -> dict[str, Any]:
    """Open a URL in the local default browser."""
    url = (url or "").strip()
    if not url:
        return {"ok": False, "error": "url required"}
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "only http(s) urls are allowed"}
    try:
        if sys.platform == "darwin":
            subprocess.run(["open", url], check=True, timeout=5)
            return {"ok": True, "url": url, "opened": True, "method": "macos-open"}
        opened = webbrowser.open(url)
        return {"ok": bool(opened), "url": url, "opened": bool(opened), "method": "webbrowser"}
    except Exception as exc:
        return {"ok": False, "url": url, "error": str(exc)}


def search(query: str, engine: str = "google") -> dict[str, Any]:
    """Open a search query in the local default browser."""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query required"}
    engine = (engine or "google").lower()
    encoded = urllib.parse.quote(query)
    if engine in {"bing", "microsoft"}:
        url = f"https://www.bing.com/search?q={encoded}"
    elif engine in {"duckduckgo", "ddg"}:
        url = f"https://duckduckgo.com/?q={encoded}"
    else:
        url = f"https://www.google.com/search?q={encoded}"
    result = open_url(url)
    return {**result, "query": query, "engine": engine}


def fetch_text(url: str, selector: str | None = None, timeout_ms: int = 15000) -> dict[str, Any]:
    """Use Playwright to open a page and extract visible text."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {"ok": False, "error": f"playwright is not installed: {exc}"}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            text = page.locator(selector).inner_text(timeout=timeout_ms) if selector else page.locator("body").inner_text(timeout=timeout_ms)
            title = page.title()
            browser.close()
            return {"ok": True, "url": url, "title": title, "text": text[:20000]}
    except Exception as exc:
        return {"ok": False, "url": url, "error": str(exc)}


def screenshot(url: str, path: str, timeout_ms: int = 15000) -> dict[str, Any]:
    """用 Playwright 截图。"""
    py_error = ""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        py_error = f"python playwright unavailable: {exc}"
    else:
        try:
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                page.screenshot(path=path, full_page=True)
                browser.close()
                return {"ok": True, "url": url, "path": path, "method": "python-playwright"}
        except Exception as exc:
            py_error = f"python playwright failed: {exc}"

    node_result = _screenshot_with_node_playwright(url, path, timeout_ms)
    if node_result.get("ok"):
        return node_result
    node_error = node_result.get("error") or "node playwright unavailable"
    return {"ok": False, "url": url, "path": path, "error": f"{py_error}; {node_error}".strip("; ")}


def _screenshot_with_node_playwright(url: str, path: str, timeout_ms: int) -> dict[str, Any]:
    node, env = _node_playwright_runtime()
    if not node:
        return {"ok": False, "error": "node executable not found"}

    Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    script = f"""
const {{ chromium }} = require('playwright');
(async () => {{
  const browser = await chromium.launch({{ headless: true }});
  const page = await browser.newPage({{ viewport: {{ width: 960, height: 720 }} }});
  await page.goto({json.dumps(url)}, {{ waitUntil: 'domcontentloaded', timeout: {int(timeout_ms)} }});
  await page.screenshot({{ path: {json.dumps(str(Path(path).expanduser()))}, fullPage: true }});
  const title = await page.title();
  await browser.close();
  console.log(JSON.stringify({{ ok: true, title }}));
}})().catch(err => {{
  console.error(err && (err.stack || err.message) || String(err));
  process.exit(1);
}});
"""
    try:
        proc = subprocess.run(
            [node, "-e", script],
            capture_output=True,
            text=True,
            timeout=max(5, int(timeout_ms / 1000) + 5),
            env=env,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or proc.stdout or "").strip()[:2000]}
    title = ""
    try:
        payload = json.loads((proc.stdout or "{}").strip().splitlines()[-1])
        title = str(payload.get("title") or "")
    except Exception:
        pass
    return {"ok": True, "url": url, "path": path, "title": title, "method": "node-playwright"}


def _node_playwright_runtime() -> tuple[str, dict[str, str]] | tuple[None, dict[str, str]]:
    env = dict(os.environ)
    bundle = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies"
    bundled_node = bundle / "node/bin/node"
    bundled_modules = bundle / "node/node_modules"
    if bundled_node.exists() and bundled_modules.exists():
        env["NODE_PATH"] = str(bundled_modules)
        return str(bundled_node), env
    node = shutil.which("node")
    if node:
        return node, env
    return None, env


def unavailable() -> dict[str, Any]:
    return {
        "ok": False,
        "error": "Use browser_open or browser_search. Headless browser_fetch_text/browser_screenshot require playwright.",
    }
