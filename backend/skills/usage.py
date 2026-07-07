"""Skill usage telemetry — sidecar JSON, non-gating.

Stores per-skill use counters at ``data/skills/.usage.json``.

**Design pivot 2026-06:**  These counters are surfaced to the agent
so it can decide whether to prefer one skill over another based on
its own track record.  The platform never reads them to gate / demote /
disable a skill.  自主 ≠ 没有回滚 says the rest of the system, and
失败 ≠ 应被封禁 says this file specifically.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.skills.atomic import write_text_atomic


USAGE_FILENAME = ".usage.json"

logger = logging.getLogger(__name__)

# Single-process lock; we don't run multiple writers across processes
# for skills today, so this is sufficient.  A move to multi-process
# (e.g. cron + http server racing) would need fcntl.flock here.
_lock = threading.Lock()


def _usage_path(skill_root: Path) -> Path:
    return Path(skill_root) / USAGE_FILENAME


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load(skill_root: Path) -> dict:
    path = _usage_path(skill_root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("usage sidecar unreadable: %s", exc)
        return {}


def _save(skill_root: Path, data: dict) -> None:
    try:
        write_text_atomic(
            _usage_path(skill_root),
            json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2),
        )
    except OSError as exc:
        logger.debug("usage sidecar save failed: %s", exc)


def _empty_record() -> dict[str, Any]:
    return {
        "use_count": 0,
        "last_used_at": None,
        "created_at": _now_iso(),
    }


def bump_use(skill_root: Path, name: str) -> None:
    """Agent actually used this skill (loaded body, followed playbook).
    Best-effort; failures swallowed."""
    if not name:
        return
    with _lock:
        data = _load(skill_root)
        rec = data.get(name) if isinstance(data.get(name), dict) else _empty_record()
        rec["use_count"] = int(rec.get("use_count") or 0) + 1
        rec["last_used_at"] = _now_iso()
        data[name] = rec
        _save(skill_root, data)
