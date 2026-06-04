"""User-defined cron jobs — Hermes-parity scheduled tasks.

A user-defined cron is a `(prompt, interval_seconds, delivery_target)`
tuple.  The runtime scheduler runs each enabled cron on its interval;
each run invokes `Commander.handle_message(prompt)` and (optionally)
delivers the reply text via `send_message` to a target channel.

Storage is a JSON file at `data/user_crons.json` to keep startup paths
predictable and avoid schema migrations for the v1.  At backend startup
`load_and_schedule` reads the file and registers each enabled cron with
RuntimeScheduler under id `user-cron-{cron_id}`.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Callable


logger = logging.getLogger(__name__)


_PREFIX = "user-cron-"
_MIN_INTERVAL = 60       # 1 minute minimum to avoid runaway loops
_MAX_INTERVAL = 60 * 60 * 24 * 30  # 30 days


def _store_path(project_root: Path) -> Path:
    d = Path(project_root) / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d / "user_crons.json"


def load(project_root: Path) -> list[dict[str, Any]]:
    fp = _store_path(project_root)
    if not fp.exists():
        return []
    try:
        items = json.loads(fp.read_text(encoding="utf-8")) or []
        return items if isinstance(items, list) else []
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("user_crons store unreadable: %s", exc)
        return []


def save(project_root: Path, items: list[dict[str, Any]]) -> None:
    _store_path(project_root).write_text(
        json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def validate(payload: dict, existing: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Validate + normalize a cron payload.  Raises ValueError on invalid."""
    name = str(payload.get("name") or "").strip()
    prompt = str(payload.get("prompt") or "").strip()
    interval = int(payload.get("interval_seconds") or 0)
    if not name:
        raise ValueError("name is required")
    if not prompt:
        raise ValueError("prompt is required")
    if interval < _MIN_INTERVAL:
        raise ValueError(f"interval_seconds must be ≥ {_MIN_INTERVAL}")
    if interval > _MAX_INTERVAL:
        raise ValueError(f"interval_seconds must be ≤ {_MAX_INTERVAL}")

    target = str(payload.get("target") or "web").lower()
    if target not in {"web", "telegram", "whatsapp", "slack", "none"}:
        raise ValueError(f"target must be one of web/telegram/whatsapp/slack/none, got {target}")

    cron_id = str(payload.get("id") or "").strip() or uuid.uuid4().hex[:10]
    if existing and any(c.get("id") == cron_id for c in existing):
        raise ValueError(f"cron id already exists: {cron_id}")

    return {
        "id": cron_id,
        "name": name,
        "prompt": prompt,
        "interval_seconds": interval,
        "target": target,
        "target_chat_id": str(payload.get("target_chat_id") or "") or None,
        "enabled": bool(payload.get("enabled", True)),
        "created_at": time.time(),
        "last_run_at": None,
        "last_status": None,
        "last_error": None,
        "last_result": None,
        "run_count": 0,
    }


def _make_runner(cron: dict[str, Any], commander: Any, send_msg: Callable[..., Any], project_root: Path):
    """Build the closure the scheduler will invoke each tick."""

    async def _run() -> dict[str, Any]:
        cron_id = cron["id"]
        try:
            result = await commander.handle_message(cron["prompt"], channel=f"cron:{cron_id}")
            reply = (result or {}).get("text") or ""
            delivery: dict[str, Any] | None = None
            target = cron.get("target") or "none"
            if target not in ("none", "web") and reply:
                delivery = await send_msg(reply, target=target, chat_id=cron.get("target_chat_id"))
            outcome = {"ok": True, "reply_preview": reply[:160], "delivery": delivery}
        except Exception as exc:  # noqa: BLE001
            logger.exception("user cron %s failed", cron_id)
            outcome = {"ok": False, "error": str(exc)}

        # Update store with last run outcome (re-read in case sibling crons changed it)
        items = load(project_root)
        for c in items:
            if c.get("id") == cron_id:
                c["last_run_at"] = time.time()
                c["last_status"] = "ok" if outcome["ok"] else "failed"
                c["last_error"] = None if outcome["ok"] else outcome.get("error")
                c["last_result"] = outcome.get("reply_preview")
                c["run_count"] = int(c.get("run_count") or 0) + 1
                break
        save(project_root, items)
        return outcome

    return _run


def schedule_cron(scheduler: Any, cron: dict[str, Any], commander: Any, send_msg: Callable[..., Any], project_root: Path) -> None:
    """Add or refresh a cron in the scheduler."""
    job_id = _PREFIX + cron["id"]
    if scheduler.has_job(job_id):
        scheduler.remove_job(job_id)
    if not cron.get("enabled"):
        return
    scheduler.add_interval_job(
        job_id,
        int(cron["interval_seconds"]),
        _make_runner(cron, commander, send_msg, project_root),
    )


def unschedule_cron(scheduler: Any, cron_id: str) -> None:
    scheduler.remove_job(_PREFIX + cron_id)


def load_and_schedule(scheduler: Any, commander: Any, send_msg: Callable[..., Any], project_root: Path) -> int:
    """Called once at startup. Returns number of crons registered."""
    crons = load(project_root)
    registered = 0
    for c in crons:
        if c.get("enabled"):
            schedule_cron(scheduler, c, commander, send_msg, project_root)
            registered += 1
    return registered
