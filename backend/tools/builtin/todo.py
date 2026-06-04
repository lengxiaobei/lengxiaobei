"""User-facing todo list tool — Hermes parity.

A persistent, per-session todo list the agent can use as a working
memory for multi-step tasks.  Stored as JSON under DATA_DIR/tools/
todos/ so multiple sessions don't clobber each other.

API surface (all reachable via the `todo` tool name):
    todo(action="list", session=...)               → {items: [...]}
    todo(action="add", text=..., session=...)      → {item: {...}}
    todo(action="check", id=..., session=...)      → mark done
    todo(action="uncheck", id=..., session=...)    → mark undone
    todo(action="remove", id=..., session=...)     → delete
    todo(action="clear", session=...)              → drop all

The `session` is a free-form string the agent picks (defaults to "default").
This lets `/api/sessions` map directly to a todo list namespace.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any


def _store_dir(root: Path) -> Path:
    d = root / "data" / "tools" / "todos"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load(root: Path, session: str) -> list[dict[str, Any]]:
    fp = _store_dir(root) / f"{_safe(session)}.json"
    if not fp.exists():
        return []
    try:
        return json.loads(fp.read_text(encoding="utf-8")) or []
    except (json.JSONDecodeError, OSError):
        return []


def _save(root: Path, session: str, items: list[dict[str, Any]]) -> None:
    fp = _store_dir(root) / f"{_safe(session)}.json"
    fp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _safe(session: str) -> str:
    """Make a session name safe for a filename — slashes/dots stripped."""
    cleaned = "".join(c if c.isalnum() or c in "-_" else "_" for c in (session or "default"))
    return cleaned[:80] or "default"


def make_todo_tool(project_root: Path):
    """Return a callable suitable for `ToolRegistry.register('todo', ...)`."""

    root = Path(project_root)

    def todo(
        action: str = "list",
        text: str = "",
        id: str | None = None,
        session: str = "default",
    ) -> dict[str, Any]:
        items = _load(root, session)
        action = (action or "list").lower()

        if action == "list":
            return {"items": items, "session": session, "count": len(items)}

        if action == "add":
            text = (text or "").strip()
            if not text:
                return {"error": "text is required for add"}
            new = {
                "id": uuid.uuid4().hex[:8],
                "text": text,
                "done": False,
                "created_at": time.time(),
            }
            items.append(new)
            _save(root, session, items)
            return {"item": new, "session": session}

        if action in ("check", "uncheck", "remove"):
            if not id:
                return {"error": f"id is required for {action}"}
            target = next((it for it in items if it.get("id") == id), None)
            if target is None:
                return {"error": f"todo not found: {id}"}
            if action == "check":
                target["done"] = True
                target["completed_at"] = time.time()
            elif action == "uncheck":
                target["done"] = False
                target.pop("completed_at", None)
            else:  # remove
                items.remove(target)
            _save(root, session, items)
            return {"item": target, "session": session, "action": action}

        if action == "clear":
            _save(root, session, [])
            return {"cleared": True, "session": session}

        return {
            "error": f"unknown action: {action}",
            "valid_actions": ["list", "add", "check", "uncheck", "remove", "clear"],
        }

    return todo
