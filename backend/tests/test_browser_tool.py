from __future__ import annotations

from types import SimpleNamespace

from backend.tools.builtin import browser


def test_screenshot_falls_back_to_bundled_node_playwright(monkeypatch, tmp_path) -> None:
    calls = []

    monkeypatch.setattr(browser, "_node_playwright_runtime", lambda: ("/fake/node", {"NODE_PATH": "/fake/modules"}))

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout='{"ok":true,"title":"Preview"}\n',
            stderr="",
        )

    monkeypatch.setattr(browser.subprocess, "run", fake_run)

    path = tmp_path / "nested" / "preview.png"
    result = browser.screenshot("file:///tmp/index.html", str(path), timeout_ms=12000)

    assert result["ok"] is True
    assert result["method"] == "node-playwright"
    assert result["title"] == "Preview"
    assert path.parent.exists()
    assert calls[0][0][:2] == ["/fake/node", "-e"]
    assert calls[0][1]["env"]["NODE_PATH"] == "/fake/modules"
