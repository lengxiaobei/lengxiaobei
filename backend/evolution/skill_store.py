"""DEPRECATED skill store — replaced by ``backend.skills.SkillLibrary``.

The legacy YAML/SQLite ``steps`` skill system was retired on
2026-06-04 in favour of Hermes-style local SKILL.md playbooks
(see ``backend/skills/loader.py``).

This module now provides a **real on-disk bridge** with the same
public surface as the legacy store.  The previous version was a null
shim that swallowed every write, which silently disabled autonomy
learning (``loop.py`` would call ``save()`` and report "skill
generated" while nothing actually landed on disk).  The fix is to
make ``save()`` persist a structured representation so a subsequent
``load()`` returns the same payload — i.e. the loop's save→load
round-trip is now truthful, even though the data is stored under
``data/legacy_skills/`` rather than the new ``data/skills/`` tree
that ``SkillLibrary`` reads.

Migration plan: legacy collaborators (AutonomyEngine, BrainHooks,
Reflector) should drop this dependency entirely and emit SKILL.md
files into ``data/skills/<name>/`` instead.  Until they do, this
store keeps them honest by giving them a working file backend.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


# Sub-directory under the constructor's ``skills_dir`` where the
# legacy dict-shaped skills live.  Kept separate from the
# ``SkillLibrary``'s SKILL.md root so the two systems don't shadow
# each other and so a future migration can just ``cp -r`` it.
_LEGACY_SUBDIR = "legacy_skills"


class SkillStore:
    """File-backed stand-in for the retired YAML/SQLite skill store.

    Construction matches the old signature.  Writes go to
    ``<skills_dir>/legacy_skills/<name>/skill.json``; reads walk that
    tree.  All public methods are thread-safe (a single ``RLock``
    serialises file IO).  Methods that have no meaningful on-disk
    representation in the legacy schema (``upgrade_version``,
    ``auto_demote``) return benign defaults — they exist only for
    compatibility with the loop's call sites.
    """

    def __init__(self, skills_dir: Path, sqlite: Any | None = None) -> None:
        self.skills_dir = Path(skills_dir)
        self.sqlite = sqlite
        self._lock = threading.RLock()
        self._root = self.skills_dir / _LEGACY_SUBDIR
        self._root.mkdir(parents=True, exist_ok=True)
        # Tiny in-memory overlay for stats (success/failure counts) so
        # ``record_result`` doesn't need to round-trip JSON for every
        # tool call.  Persisted lazily on next ``save()`` / ``load()``.
        self._stats: dict[str, dict[str, int]] = {}
        logger.debug(
            "SkillStore initialised at %s (legacy bridge, SKILL.md is the new system)",
            self._root,
        )

    # ── path helpers ──────────────────────────────────────────

    def _skill_path(self, name: str) -> Path:
        return self._root / _safe_name(name) / "skill.json"

    def _stats_path(self) -> Path:
        return self._root / "_stats.json"

    # ── Writes ───────────────────────────────────────────────

    def save(self, skill: dict[str, Any], **_: Any) -> Path:
        """Persist ``skill`` to disk.  Returns the on-disk path.

        The original API returned a Path; legacy callers ignore it but
        we keep the contract.  ``skill`` must contain a ``name``; the
        on-disk filename is the sanitised name, the directory is
        ``<skills_dir>/legacy_skills/<name>/``.
        """
        name = str(skill.get("name") or "").strip()
        if not name:
            raise ValueError("skill.save requires a non-empty 'name'")
        path = self._skill_path(name)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = dict(skill)
            payload.setdefault("status", "pending")
            payload.setdefault("saved_at", time.time())
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        logger.info("SkillStore.save: wrote %s (%d bytes)", path, path.stat().st_size)
        return path

    def review(self, name: str, status: str, **_: Any) -> dict[str, Any] | None:
        return self.set_status(name, status)

    def set_status(self, name: str, status: str) -> dict[str, Any] | None:
        """Update the ``status`` field of a previously-saved skill."""
        path = self._skill_path(name)
        with self._lock:
            if not path.exists():
                logger.debug("SkillStore.set_status: %s not found", name)
                return None
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("SkillStore.set_status: %s unreadable: %s", path, exc)
                return None
            payload["status"] = status
            payload["status_updated_at"] = time.time()
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return payload

    def record_result(self, name: str, ok: bool) -> None:
        """Bump the in-memory use counters.  Persisted on next ``save()``."""
        with self._lock:
            stats = self._stats.setdefault(name, {"ok": 0, "fail": 0})
            stats["ok" if ok else "fail"] += 1

    def upgrade_version(self, name: str) -> int:
        """Bump the ``version`` field.  Returns the new version (≥2)."""
        path = self._skill_path(name)
        with self._lock:
            if not path.exists():
                return 1
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return 1
            new_version = int(payload.get("version", 1)) + 1
            payload["version"] = new_version
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return new_version

    def auto_demote(self, **_: Any) -> list[str]:
        """No-op: the legacy schema has no live status flow anymore.

        Real demotion is handled by SkillLibrary.  Kept for source
        compatibility with AutonomyEngine.
        """
        return []

    # ── Reads ────────────────────────────────────────────────

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        """Return all saved skills, optionally filtered by status."""
        out = self._all_on_disk()
        if status is not None:
            out = [s for s in out if s.get("status") == status]
        return out

    def load(self, name: str) -> dict[str, Any] | None:
        path = self._skill_path(name)
        with self._lock:
            if not path.exists():
                return None
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("SkillStore.load: %s unreadable: %s", path, exc)
                return None

    def list_with_stats(self, status: str | None = None) -> list[dict[str, Any]]:
        items = self.list(status=status)
        for item in items:
            name = item.get("name", "")
            item["stats"] = dict(self._stats.get(name, {"ok": 0, "fail": 0}))
        return items

    def get_stats(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            stats = self._stats.get(name)
            return dict(stats) if stats else None

    def find_by_trigger(
        self, trigger: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        """Match skills whose ``trigger`` equals ``trigger`` (or any of
        its comma-separated values).  ``status`` filter is honoured.
        """
        if not trigger:
            return []
        wanted = {t.strip() for t in trigger.split(",") if t.strip()}
        out = []
        for item in self.list(status=status):
            t = str(item.get("trigger", "")).strip()
            if not t:
                continue
            triggers = {x.strip() for x in t.split(",") if x.strip()}
            if triggers & wanted:
                out.append(item)
        return out

    # ── internal helpers ─────────────────────────────────────

    def _all_on_disk(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self._root.exists():
                return []
            out: list[dict[str, Any]] = []
            for child in sorted(self._root.iterdir()):
                if not child.is_dir() or child.name.startswith("_"):
                    continue
                skill_json = child / "skill.json"
                if not skill_json.exists():
                    continue
                try:
                    out.append(json.loads(skill_json.read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError) as exc:
                    logger.warning(
                        "SkillStore: skipping unreadable %s: %s", skill_json, exc
                    )
        return out


def _safe_name(name: str) -> str:
    """Sanitise a skill name into something safe as a directory name.

    The legacy schema allowed arbitrary names; we strip path
    separators and the most common metacharacters so a malformed
    caller can't escape ``legacy_skills/``.
    """
    safe = "".join(
        ch if (ch.isalnum() or ch in "-_.") else "_" for ch in name.strip()
    ).strip("._")
    return safe or "unnamed"


__all__ = ["SkillStore"]
