"""User-defined cron jobs — Hermes-parity scheduled tasks.

A user-defined cron is a `(prompt, schedule, delivery_target)` tuple
where ``schedule`` is either:

* ``interval_seconds`` (int ≥ 60, ≤ 30 days)   — fire every N seconds
* ``cron_expr`` (str, classic 5-field crontab)  — fire on cron schedule

The runtime scheduler runs each enabled cron; each run invokes
`Commander.handle_message(prompt)` and (optionally) delivers the reply
text via `send_message` to a target channel.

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
_DEFAULT_CRON_POLL = 60  # how often the scheduler ticks for cron jobs

# Optional dep — install via `pip install croniter`.  When missing we
# silently disable cron_expr support; user can still use interval_seconds.
try:
    from croniter import croniter as _croniter
except ImportError:
    _croniter = None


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


def _validate_cron_expr(expr: str) -> str:
    """Validate + canonicalise a 5-field crontab expression.

    Raises ValueError when ``croniter`` isn't installed (so the user
    learns up front rather than waiting for the first scheduled run)
    or when the expression is malformed.
    """
    expr = expr.strip()
    if not expr:
        raise ValueError("cron_expr is empty")
    if _croniter is None:
        raise ValueError(
            "cron_expr support requires the `croniter` package "
            "(`pip install croniter`)"
        )
    if not _croniter.is_valid(expr):
        raise ValueError(f"invalid cron expression: {expr!r}")
    return expr


def next_run_for(cron: dict[str, Any], base: float | None = None) -> float:
    """Compute the next fire time for a cron entry.

    Prefers ``cron_expr`` when present.  Falls back to
    ``base + interval_seconds`` otherwise.  ``base`` defaults to *now*.
    """
    base = float(base) if base is not None else time.time()
    expr = (cron.get("cron_expr") or "").strip()
    if expr and _croniter is not None:
        try:
            return float(_croniter(expr, base).get_next())
        except Exception:
            # Falls through to interval path — better to reschedule
            # roughly than to freeze the job on a transient crash.
            logger.warning("croniter failed for %r, using interval fallback", expr, exc_info=True)
    interval = int(cron.get("interval_seconds") or _DEFAULT_CRON_POLL)
    return base + max(1, interval)


def validate(payload: dict, existing: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Validate + normalize a cron payload.  Raises ValueError on invalid.

    Schedule kind:
        - Pass ``cron_expr`` (5-field crontab) for non-uniform schedules.
        - Pass ``interval_seconds`` (≥60, ≤30 days) for flat cadence.
        - **Exactly one** is required.  We refuse both-or-neither so
          there's no ambiguity about which one the scheduler obeys.
    """
    name = str(payload.get("name") or "").strip()
    prompt = str(payload.get("prompt") or "").strip()
    interval_raw = payload.get("interval_seconds")
    cron_expr_raw = str(payload.get("cron_expr") or "").strip()

    if not name:
        raise ValueError("name is required")
    if not prompt:
        raise ValueError("prompt is required")

    has_interval = interval_raw not in (None, "", 0)
    has_cron = bool(cron_expr_raw)
    if has_interval and has_cron:
        raise ValueError("provide either interval_seconds OR cron_expr, not both")
    if not has_interval and not has_cron:
        raise ValueError("provide one of interval_seconds or cron_expr")

    interval = 0
    cron_expr = ""
    if has_cron:
        cron_expr = _validate_cron_expr(cron_expr_raw)
    else:
        interval = int(interval_raw or 0)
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
        "cron_expr": cron_expr,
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
    """Add or refresh a cron in the scheduler.

    Routes to ``next_run_calculator`` when ``cron_expr`` is set so the
    scheduler fires on the right wall-clock time (e.g. 9am daily)
    instead of treating it as a flat interval.  Falls through to
    ``interval_seconds`` for legacy / simple recurring jobs.
    """
    job_id = _PREFIX + cron["id"]
    if scheduler.has_job(job_id):
        scheduler.remove_job(job_id)
    if not cron.get("enabled"):
        return
    runner = _make_runner(cron, commander, send_msg, project_root)
    expr = (cron.get("cron_expr") or "").strip()
    if expr and _croniter is not None:
        # Cron-driven: the scheduler still needs a fall-back interval
        # in case the calculator ever fails.  We pick the polling
        # cadence rather than 0 so the loop has a sane wait.
        calc = lambda now, _e=expr: float(_croniter(_e, now).get_next())  # noqa: E731
        scheduler.add_interval_job(
            job_id,
            _DEFAULT_CRON_POLL,
            runner,
            next_run_calculator=calc,
        )
    else:
        scheduler.add_interval_job(
            job_id,
            int(cron.get("interval_seconds") or _DEFAULT_CRON_POLL),
            runner,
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
