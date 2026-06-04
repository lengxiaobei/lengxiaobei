"""Clarify tool — ask the user a question and surface it to the UI.

参考来源：Hermes 的 `clarify` tool.  When the agent is uncertain, it
should ASK rather than guess.  This tool stores a pending question; the
frontend polls `/api/clarify/pending`, renders the question with the
proposed options, and posts the answer back via `/api/clarify/respond`.

Sync flavor for now — the tool returns immediately with the prompt
recorded.  The agent embeds the prompt text in its reply so the user
sees the question even before the UI panel renders.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any


def _store_path(root: Path) -> Path:
    d = root / "data" / "tools"
    d.mkdir(parents=True, exist_ok=True)
    return d / "clarifications.json"


def _load(root: Path) -> list[dict[str, Any]]:
    fp = _store_path(root)
    if not fp.exists():
        return []
    try:
        return json.loads(fp.read_text(encoding="utf-8")) or []
    except (json.JSONDecodeError, OSError):
        return []


def _save(root: Path, items: list[dict[str, Any]]) -> None:
    _store_path(root).write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def make_clarify_tool(project_root: Path):
    """Return a callable for `ToolRegistry.register('clarify', ...)`."""
    root = Path(project_root)

    def clarify(
        question: str = "",
        options: list[str] | None = None,
        free_text: bool = True,
        session: str = "default",
    ) -> dict[str, Any]:
        question = (question or "").strip()
        if not question:
            return {"error": "question is required"}

        clean_options: list[str] = []
        if options:
            if not isinstance(options, list):
                return {"error": "options must be a list of strings"}
            clean_options = [str(o).strip() for o in options if str(o).strip()]

        items = _load(root)
        record = {
            "id": uuid.uuid4().hex[:10],
            "question": question,
            "options": clean_options,
            "free_text": bool(free_text),
            "session": session,
            "status": "pending",
            "created_at": time.time(),
            "answer": None,
        }
        items.append(record)
        _save(root, items)
        return {
            "status": "pending",
            "id": record["id"],
            "question": question,
            "options": clean_options,
            "hint": "User will respond via the UI; until then, treat this as an open question.",
        }

    return clarify


# Public helpers for the route layer ────────────────────────────────


def list_pending(project_root: Path, session: str | None = None) -> list[dict[str, Any]]:
    items = [it for it in _load(Path(project_root)) if it.get("status") == "pending"]
    if session:
        items = [it for it in items if it.get("session") == session]
    return items


def respond(project_root: Path, clarify_id: str, answer: str) -> dict[str, Any]:
    items = _load(Path(project_root))
    target = next((it for it in items if it.get("id") == clarify_id), None)
    if not target:
        return {"error": f"clarify not found: {clarify_id}"}
    target["answer"] = str(answer)
    target["status"] = "answered"
    target["answered_at"] = time.time()
    _save(Path(project_root), items)
    return {"status": "answered", "id": clarify_id, "answer": target["answer"]}
