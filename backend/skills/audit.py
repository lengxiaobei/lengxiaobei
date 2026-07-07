"""Skill audit log — plain text, grep-friendly, single source of truth.

Every mutating operation on a SKILL.md (create / edit / delete /
restore) appends one line to ``data/skills/.audit.log``.  Format:

    <iso_utc> <action> <name> origin=<origin> [backup=<path>] [k=v ...]

This is **audit-only**: the platform never reads it to make a
decision.  It exists so a human (or the agent itself) can answer
"what happened to skill X" without instrumentation hassle.

The 2026-06 design pivot was clear: 信任 ≠ 没有记录.  Trusting the
agent doesn't mean throwing away the trail.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.skills.atomic import append_atomic


AUDIT_FILENAME = ".audit.log"


def _audit_path(skill_root: Path) -> Path:
    return Path(skill_root) / AUDIT_FILENAME


def append_audit(
    skill_root: Path,
    action: str,
    name: str,
    *,
    origin: str = "agent",
    backup: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Append one audit line.  Never raises — a broken audit log must
    not break the user-facing op."""
    parts = [
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        action,
        name,
        f"origin={origin}",
    ]
    if backup:
        parts.append(f"backup={backup}")
    if extra:
        for k, v in extra.items():
            parts.append(f"{k}={v}")
    line = " ".join(parts)
    try:
        append_atomic(_audit_path(skill_root), line)
    except OSError:
        # Audit failure is logged but never re-raised — the user op
        # remains the source of truth.
        import logging
        logging.getLogger(__name__).debug("audit append failed: %s", line)
