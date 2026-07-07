from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routes import local_actions


class _Tools:
    def __init__(self):
        self.calls: list[dict] = []

    def get(self, name: str):
        if name != "shell_exec":
            return None

        def shell_exec(**kwargs):
            self.calls.append(kwargs)
            return {"returncode": 0, "stdout": "", "stderr": ""}

        return shell_exec


class _Runtime:
    def __init__(self):
        self.tools = _Tools()


def _client() -> tuple[TestClient, _Runtime]:
    app = FastAPI()
    rt = _Runtime()
    app.state.runtime = rt
    app.include_router(local_actions.router, prefix="/api/local-actions")
    return TestClient(app), rt


def test_open_local_path_runs_quoted_open_command():
    client, rt = _client()

    response = client.post("/api/local-actions/open", json={"path": "/tmp/hello world.html"})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["path"] == "/tmp/hello world.html"
    assert rt.tools.calls == [
        {"command": "open '/tmp/hello world.html'", "timeout": 10}
    ]


def test_open_local_path_accepts_file_url():
    client, rt = _client()

    response = client.post(
        "/api/local-actions/open",
        json={"path": "file:///tmp/%E8%B4%AA%E5%90%83%E8%9B%87/index.html"},
    )

    assert response.status_code == 200
    assert response.json()["path"] == "/tmp/贪吃蛇/index.html"
    assert rt.tools.calls[0]["command"] == "open '/tmp/贪吃蛇/index.html'"


def test_open_local_path_rejects_remote_url():
    client, _rt = _client()

    response = client.post("/api/local-actions/open", json={"path": "https://example.com"})

    assert response.status_code == 422
    assert "only local paths" in response.text


def test_preview_local_image_returns_image_file(tmp_path: Path):
    client, _rt = _client()
    image = tmp_path / "preview.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\npreview")

    response = client.get("/api/local-actions/preview", params={"path": str(image)})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/png")
    assert response.content.startswith(b"\x89PNG")


def test_preview_local_image_rejects_non_image(tmp_path: Path):
    client, _rt = _client()
    html = tmp_path / "index.html"
    html.write_text("<html></html>", encoding="utf-8")

    response = client.get("/api/local-actions/preview", params={"path": str(html)})

    assert response.status_code == 422
    assert "image files" in response.text
