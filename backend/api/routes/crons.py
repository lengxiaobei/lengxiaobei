"""User cron API — Hermes-parity scheduled-task CRUD.

Endpoints:
  GET    /api/crons          — list all
  POST   /api/crons          — create
  GET    /api/crons/{id}     — fetch one
  PATCH  /api/crons/{id}     — edit (re-schedules on interval/target/enabled change)
  DELETE /api/crons/{id}     — remove
  POST   /api/crons/{id}/run — force-run now (no schedule change)
  POST   /api/crons/{id}/pause  — enabled=false
  POST   /api/crons/{id}/resume — enabled=true
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.api.routes import runtime
from backend.cron import user_cron
from backend.tools.builtin.send_message import send_message as builtin_send

router = APIRouter()


def _store(rt):
    return user_cron.load(rt.project_root)


def _persist(rt, items):
    user_cron.save(rt.project_root, items)


def _find(items, cron_id):
    return next((c for c in items if c.get("id") == cron_id), None)


@router.get("")
async def list_crons(rt=Depends(runtime)) -> dict:
    items = _store(rt)
    return {"items": items, "count": len(items)}


@router.post("")
async def create_cron(payload: dict, rt=Depends(runtime)) -> dict:
    items = _store(rt)
    try:
        cron = user_cron.validate(payload, existing=items)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    items.append(cron)
    _persist(rt, items)
    user_cron.schedule_cron(rt.scheduler, cron, rt.commander, builtin_send, rt.project_root)
    return {"status": "created", "cron": cron}


@router.get("/{cron_id}")
async def get_cron(cron_id: str, rt=Depends(runtime)) -> dict:
    items = _store(rt)
    target = _find(items, cron_id)
    if not target:
        raise HTTPException(status_code=404, detail=f"cron not found: {cron_id}")
    return target


@router.patch("/{cron_id}")
async def update_cron(cron_id: str, payload: dict, rt=Depends(runtime)) -> dict:
    items = _store(rt)
    target = _find(items, cron_id)
    if not target:
        raise HTTPException(status_code=404, detail=f"cron not found: {cron_id}")

    schedulable_changed = False
    if "name" in payload:
        target["name"] = str(payload["name"]).strip() or target["name"]
    if "prompt" in payload:
        new_prompt = str(payload["prompt"]).strip()
        if not new_prompt:
            raise HTTPException(status_code=422, detail="prompt cannot be empty")
        target["prompt"] = new_prompt
        schedulable_changed = True
    if "interval_seconds" in payload:
        iv = int(payload["interval_seconds"] or 0)
        if iv and (iv < 60 or iv > 60 * 60 * 24 * 30):
            raise HTTPException(status_code=422, detail="interval_seconds must be 60–2592000")
        target["interval_seconds"] = iv
        # Switching to interval clears any prior cron_expr so the two
        # never both fire on the same job.
        if iv:
            target["cron_expr"] = ""
        schedulable_changed = True
    if "cron_expr" in payload:
        from backend.cron.user_cron import _validate_cron_expr
        expr_raw = str(payload["cron_expr"] or "").strip()
        if expr_raw:
            try:
                target["cron_expr"] = _validate_cron_expr(expr_raw)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            target["interval_seconds"] = 0
        else:
            target["cron_expr"] = ""
        schedulable_changed = True
    if "target" in payload:
        t = str(payload["target"]).lower()
        if t not in {"web", "telegram", "whatsapp", "slack", "none"}:
            raise HTTPException(status_code=422, detail=f"invalid target: {t}")
        target["target"] = t
        schedulable_changed = True
    if "target_chat_id" in payload:
        target["target_chat_id"] = str(payload["target_chat_id"]) or None
        schedulable_changed = True
    if "enabled" in payload:
        target["enabled"] = bool(payload["enabled"])
        schedulable_changed = True

    _persist(rt, items)
    if schedulable_changed:
        user_cron.schedule_cron(rt.scheduler, target, rt.commander, builtin_send, rt.project_root)
    return {"status": "updated", "cron": target}


@router.delete("/{cron_id}")
async def delete_cron(cron_id: str, rt=Depends(runtime)) -> dict:
    items = _store(rt)
    if not _find(items, cron_id):
        raise HTTPException(status_code=404, detail=f"cron not found: {cron_id}")
    items = [c for c in items if c.get("id") != cron_id]
    _persist(rt, items)
    user_cron.unschedule_cron(rt.scheduler, cron_id)
    return {"status": "deleted", "id": cron_id}


@router.post("/{cron_id}/run")
async def run_now(cron_id: str, rt=Depends(runtime)) -> dict:
    """Force-run a cron immediately without changing its schedule."""
    job_id = f"user-cron-{cron_id}"
    if not rt.scheduler.has_job(job_id):
        # Cron exists but isn't scheduled (e.g. paused) — schedule a one-shot
        items = _store(rt)
        cron = _find(items, cron_id)
        if not cron:
            raise HTTPException(status_code=404, detail=f"cron not found: {cron_id}")
        runner = user_cron._make_runner(cron, rt.commander, builtin_send, rt.project_root)
        result = await runner()
        return {"status": "ran", "id": cron_id, "result": result}
    return await rt.scheduler.run_now(job_id)


@router.post("/{cron_id}/pause")
async def pause_cron(cron_id: str, rt=Depends(runtime)) -> dict:
    return await update_cron(cron_id, {"enabled": False}, rt=rt)


@router.post("/{cron_id}/resume")
async def resume_cron(cron_id: str, rt=Depends(runtime)) -> dict:
    return await update_cron(cron_id, {"enabled": True}, rt=rt)
