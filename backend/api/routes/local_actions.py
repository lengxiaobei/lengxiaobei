"""Local desktop actions exposed to the web UI.

These endpoints are intentionally tiny wrappers around trusted runtime
tools. They make UI buttons behave like the chat command "open this"
without exposing arbitrary shell strings to the browser.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.api.routes import runtime

router = APIRouter()

_PREVIEW_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class OpenLocalPathRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


def _normalize_local_path(raw_path: str) -> str:
    value = (raw_path or "").strip()
    if not value:
        raise HTTPException(status_code=422, detail="path is required")

    parsed = urlparse(value)
    if parsed.scheme and parsed.scheme != "file":
        raise HTTPException(status_code=422, detail="only local paths can be opened")
    if parsed.scheme == "file":
        value = unquote(parsed.path or "")

    path = Path(value).expanduser()
    if not path.is_absolute():
        raise HTTPException(status_code=422, detail="path must be absolute")
    return str(path)


def _preview_file_response(path: str) -> FileResponse:
    local = Path(_normalize_local_path(path)).expanduser()
    suffix = local.suffix.lower()
    if suffix not in _PREVIEW_MEDIA_TYPES:
        raise HTTPException(status_code=422, detail="preview only supports image files")
    if not local.exists() or not local.is_file():
        raise HTTPException(status_code=404, detail="preview file not found")
    return FileResponse(
        str(local),
        media_type=_PREVIEW_MEDIA_TYPES[suffix],
        filename=local.name,
    )


@router.post("/open")
async def open_local_path(payload: OpenLocalPathRequest, rt=Depends(runtime)) -> dict:
    path = _normalize_local_path(payload.path)
    shell_exec = rt.tools.get("shell_exec") if rt and rt.tools else None
    if not shell_exec:
        raise HTTPException(status_code=503, detail="shell_exec unavailable")

    command = f"open {shlex.quote(path)}"
    result = shell_exec(command=command, timeout=10)
    ok = isinstance(result, dict) and int(result.get("returncode") or 0) == 0
    return {
        "ok": ok,
        "path": path,
        "command": command,
        "result": result,
        "error": "" if ok else _open_error(result),
    }


@router.get("/preview")
async def preview_local_image(path: str) -> FileResponse:
    return _preview_file_response(path)


def _open_error(result: object) -> str:
    if isinstance(result, dict):
        return str(result.get("stderr") or result.get("error") or result.get("stdout") or "").strip()
    return "open command failed"
