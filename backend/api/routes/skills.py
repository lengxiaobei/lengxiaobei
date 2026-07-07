"""Skills API — Hermes-style local SKILL.md library.

Replaces the legacy draft / approve / execute / failure-pattern / bulk
surface.  Skills are now playbooks discovered from
``data/skills/<name>/SKILL.md``; the runtime matches them against
the user message and injects the matched body into the model's
system prompt.  Nothing is "executed" — the playbook tells the model
what tools to use, and the model uses them.

Per the 2026-06 design pivot:
- Agent + user have full CRUD; no approval, no scanner, no quarantine.
- Mutating ops are wrapped by ``SkillLibrary`` which auto-backs-up to
  ``data/skills/.backups/<name>-<unix_ts>/`` and appends an audit-log
  line to ``data/skills/.audit.log``.  Recovery is the safety net.

Endpoints (active SKILL.md library):

  GET    /api/skills                       list (summary)
  GET    /api/skills/errors                last reload's parse errors
  POST   /api/skills/reload                re-walk the directory
  GET    /api/skills/{name}                full detail (body included)
  POST   /api/skills                       create  {name, body, frontmatter?}
  PUT    /api/skills/{name}                edit/overwrite  {body, frontmatter?}
  DELETE /api/skills/{name}                soft-delete (snapshot kept)
  GET    /api/skills/{name}/backups        list this skill's snapshots
  POST   /api/skills/{name}/restore        restore latest or {timestamp}

Legacy SQLite/YAML skill export endpoints were removed.  Historical exports live
outside the runtime API; the product has one skill path: SKILL.md.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.api.routes import runtime

router = APIRouter()


def _library(rt):
    lib = getattr(rt, "skill_library", None)
    if lib is None:
        raise HTTPException(status_code=503, detail="skill library not configured")
    return lib


# ── Read: active library ─────────────────────────────────────────


@router.get("")
async def list_skills(rt=Depends(runtime)) -> dict:
    lib = _library(rt)
    return {"items": [s.to_summary() for s in lib.all()]}


@router.get("/errors")
async def list_errors(rt=Depends(runtime)) -> dict:
    """Surface any SKILL.md that failed to parse on last reload."""
    lib = _library(rt)
    return {"items": lib.errors()}


@router.post("/reload")
async def reload_skills(rt=Depends(runtime)) -> dict:
    lib = _library(rt)
    return lib.reload()


# ── Mutate: create / edit / delete / restore ─────────────────────


@router.post("")
async def create_skill(payload: dict, rt=Depends(runtime)) -> dict:
    """Create a new SKILL.md.

    Payload:
      name (str, required)        — folder name + frontmatter ``name`` field
      body (str, required)        — markdown body
      frontmatter (dict, optional)— additional frontmatter; ``description`` required somewhere

    Existing file with same name? → 409 (use PUT for overwrite).
    Auto-backup + audit happen inside SkillLibrary.write_skill.
    """
    lib = _library(rt)
    name = str(payload.get("name") or "").strip()
    body = str(payload.get("body") or "")
    fm = payload.get("frontmatter") or {}
    if not isinstance(fm, dict):
        raise HTTPException(status_code=422, detail="frontmatter must be a dict")
    if not name:
        raise HTTPException(status_code=422, detail="name is required")
    if lib.get(name) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"skill '{name}' already exists — use PUT to overwrite",
        )
    try:
        return lib.write_skill(name=name, body=body, frontmatter=fm, origin="user_http")
    except Exception as exc:  # noqa: BLE001
        # Per pivot: failures are recorded + recoverable, not silently masked.
        raise HTTPException(status_code=422, detail=f"{type(exc).__name__}: {exc}")

# ── Per-skill detail + mutating endpoints (catch-all paths) ──────


@router.get("/{name}")
async def get_skill(name: str, rt=Depends(runtime)) -> dict:
    lib = _library(rt)
    skill = lib.get(name)
    if not skill:
        raise HTTPException(status_code=404, detail=f"skill not found: {name}")
    return skill.to_detail()


@router.put("/{name}")
async def edit_skill(name: str, payload: dict, rt=Depends(runtime)) -> dict:
    """Overwrite a skill.  Auto-backup before write.

    Payload:
      body (str, required)
      frontmatter (dict, optional) — pass to round-trip preserved fields
    """
    lib = _library(rt)
    body = str(payload.get("body") or "")
    fm = payload.get("frontmatter") or {}
    if not isinstance(fm, dict):
        raise HTTPException(status_code=422, detail="frontmatter must be a dict")
    # Allow editing a missing skill as long as we have enough to create —
    # mirrors the agent tool's behavior, but for HTTP we prefer the
    # stricter "must exist for PUT" semantics so the API is RESTful.
    if lib.get(name) is None:
        raise HTTPException(
            status_code=404,
            detail=f"skill '{name}' not found — POST /api/skills to create",
        )
    try:
        return lib.write_skill(name=name, body=body, frontmatter=fm, origin="user_http")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"{type(exc).__name__}: {exc}")


@router.delete("/{name}")
async def delete_skill(name: str, rt=Depends(runtime)) -> dict:
    """Soft-delete (snapshot kept under .backups/).  Recover with POST /restore."""
    lib = _library(rt)
    if lib.get(name) is None:
        raise HTTPException(status_code=404, detail=f"skill not found: {name}")
    result = lib.delete_skill(name, origin="user_http")
    if not result.get("ok"):
        raise HTTPException(status_code=422, detail=result.get("error", "delete failed"))
    return result


@router.get("/{name}/backups")
async def list_skill_backups(name: str, rt=Depends(runtime)) -> dict:
    """List snapshots taken for this skill (most recent first)."""
    lib = _library(rt)
    return {"items": lib.list_backups(name)}


@router.post("/{name}/restore")
async def restore_skill(name: str, payload: dict | None = None, rt=Depends(runtime)) -> dict:
    """Restore a snapshot.  Optional payload ``{timestamp: float}`` picks
    a specific snapshot; otherwise the most recent wins.  An existing
    live copy is itself backed up first, so restoring is also reversible.
    """
    lib = _library(rt)
    ts = None
    if payload and "timestamp" in payload:
        try:
            ts = float(payload["timestamp"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="timestamp must be a number")
    result = lib.restore_skill(name, timestamp=ts, origin="user_http")
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error", "restore failed"))
    return result
