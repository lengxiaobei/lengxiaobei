from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routes import local_actions


class _Tools:
    def __init__(self, *, returncode: int = 0):
        self.calls: list[dict] = []
        self.returncode = returncode

    def get(self, name: str):
        if name != "shell_exec":
            return None

        def shell_exec(**kwargs):
            self.calls.append(kwargs)
            return {
                "returncode": self.returncode,
                "stdout": "raw stdout",
                "stderr": "raw stderr",
            }

        return shell_exec


class _Runtime:
    def __init__(self, *, returncode: int = 0, with_shell: bool = True):
        self.tools = _Tools(returncode=returncode) if with_shell else {}


def _client(*, returncode: int = 0, with_shell: bool = True) -> tuple[TestClient, _Runtime]:
    app = FastAPI()
    rt = _Runtime(returncode=returncode, with_shell=with_shell)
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
    assert "command" not in body
    assert "result" not in body
    assert "stdout" not in response.text
    assert "stderr" not in response.text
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


def test_open_local_path_hides_shell_failure_details():
    client, _rt = _client(returncode=1)

    response = client.post("/api/local-actions/open", json={"path": "/tmp/missing.html"})

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "ok": False,
        "path": "/tmp/missing.html",
        "error": "系统没能打开这个文件",
    }
    assert "raw stdout" not in response.text
    assert "raw stderr" not in response.text
    assert "command" not in body
    assert "result" not in body


def test_open_local_path_hides_missing_shell_tool_name():
    client, _rt = _client(with_shell=False)

    response = client.post("/api/local-actions/open", json={"path": "/tmp/missing.html"})

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "ok": False,
        "path": "/tmp/missing.html",
        "error": "系统没能打开这个文件",
    }
    assert "shell_exec" not in response.text
    assert "unavailable" not in response.text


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
