"""Local SKILL.md loader for curated playbook discovery.

Replaces the legacy SQLite/YAML `steps` skill system.  A skill is now
a single ``SKILL.md`` file with a YAML frontmatter block and a markdown
body:

    ---
    name: weather
    description: >
      When the user asks about weather, follow this playbook ...
    tags: [weather, web]
    updated: 2026-06-04
    ---

    # Weather Lookup
    ## When To Use
    ...

The body is *instructions for the agent*, not executable code.  At
runtime, the Commander matches the user message against descriptions
and tags, then injects the matched body into the system prompt so the
LLM can follow the playbook using the regular tool surface.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import yaml


logger = logging.getLogger(__name__)


SKILL_FILENAME = "SKILL.md"
MAX_BODY_BYTES = 64 * 1024  # 64 KB hard cap, prevents abuse
MAX_FRONTMATTER_BYTES = 4 * 1024
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,63}$")
# Directories under data/skills/ that should never be treated as skill
# folders (backups, hidden cache, scratch).
_RESERVED_NAMES = frozenset({".backups", ".usage", ".audit", "node_modules"})
# When the matcher scores zero for every skill, fall back to this
# one — its playbook teaches the model to PAUSE and ask the user
# for clarification instead of fishing for answers with tools.
FALLBACK_SKILL_NAME = "general_task"


@dataclass(frozen=True)
class Skill:
    """One loaded SKILL.md ready for matching / injection.

    The schema is intentionally **lossless on the user-visible side**:
    we parse and surface a small set of validated fields (``name``,
    ``description``, ``tags``, ``updated``) AND keep every other
    frontmatter key in ``extras`` so editing a SKILL.md through the
    API / agent tools doesn't silently drop ``author``, ``license``,
    ``version``, ``platforms``, ``prerequisites``,
    ``required_environment_variables``, or anything nested under
    ``metadata.lengxiaobei.*``.

    Per the 2026-06 design pivot: **we do NOT enforce limits, just
    preserve them**.  Hard cap is the file-size limit (loader-level)
    and the YAML safe-load guard.  Everything else is the author's call.
    """

    name: str
    description: str
    tags: tuple[str, ...]
    updated: str
    body: str
    path: Path
    loaded_at: float = field(default_factory=time.time)
    # Pre-computed lowercase token bag for cheap matching.
    haystack: str = ""
    # Lossless frontmatter — everything from the YAML that ISN'T in the
    # validated fields above.  Surfaced verbatim on to_detail() and
    # round-tripped on save so editors don't lose fields they didn't
    # touch.
    extras: dict = field(default_factory=dict)

    # ── Surfaced field shortcuts (read straight off extras) ──
    # These give callers (and the UI) a stable accessor for the common
    # optional fields without needing to know about ``extras``.

    @property
    def author(self) -> str | None:
        val = self.extras.get("author") if self.extras else None
        return str(val) if isinstance(val, str) and val.strip() else None

    @property
    def license(self) -> str | None:
        val = self.extras.get("license") if self.extras else None
        return str(val) if isinstance(val, str) and val.strip() else None

    @property
    def version(self) -> str | None:
        val = self.extras.get("version") if self.extras else None
        if val is None:
            return None
        return str(val)

    @property
    def platforms(self) -> tuple[str, ...]:
        raw = self.extras.get("platforms") if self.extras else None
        if not raw:
            return ()
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            return ()
        return tuple(str(p).strip() for p in raw if str(p).strip())

    @property
    def metadata(self) -> dict:
        """Nested metadata block, e.g. ``metadata.lengxiaobei.tags``.
        Returns an empty dict when not present.  Read-only view —
        editors should round-trip the full ``extras`` instead."""
        raw = self.extras.get("metadata") if self.extras else None
        return raw if isinstance(raw, dict) else {}

    @property
    def prerequisites(self) -> dict:
        raw = self.extras.get("prerequisites") if self.extras else None
        return raw if isinstance(raw, dict) else {}

    @property
    def required_environment_variables(self) -> list:
        raw = (
            self.extras.get("required_environment_variables")
            if self.extras else None
        )
        return raw if isinstance(raw, list) else []

    def to_summary(self) -> dict:
        """List view payload — body intentionally omitted, but the
        author / license / version / platforms fields are surfaced
        because the UI list view often wants to badge them.
        """
        return {
            "name": self.name,
            "description": self.description,
            "tags": list(self.tags),
            "updated": self.updated,
            "path": str(self.path),
            "body_bytes": len(self.body.encode("utf-8")),
            "author": self.author,
            "license": self.license,
            "version": self.version,
            "platforms": list(self.platforms),
        }

    def to_detail(self) -> dict:
        """Full view — adds body + the lossless ``extras`` dict so
        editors can round-trip arbitrary frontmatter without dropping
        unknown fields."""
        d = self.to_summary()
        d["body"] = self.body
        d["metadata"] = self.metadata
        d["prerequisites"] = self.prerequisites
        d["required_environment_variables"] = self.required_environment_variables
        # The full preserved frontmatter, in case a caller (e.g. an editor)
        # wants to round-trip without re-deriving every field.
        d["frontmatter"] = dict(self.extras)
        # Re-include validated fields so a save round-trip from frontmatter
        # alone is sufficient.
        d["frontmatter"].setdefault("name", self.name)
        d["frontmatter"].setdefault("description", self.description)
        if self.tags:
            d["frontmatter"].setdefault("tags", list(self.tags))
        if self.updated:
            d["frontmatter"].setdefault("updated", self.updated)
        return d


class SkillParseError(ValueError):
    """Raised when a SKILL.md is malformed or unsafe."""


# ── Loader / cache ─────────────────────────────────────────────


class SkillLibrary:
    """Thread-safe in-memory cache of all SKILL.md files under a root.

    The cache is populated lazily on first access and refreshed by
    explicit ``reload()`` — discovery walks the disk so newly-added
    skills appear without a restart.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._skills: dict[str, Skill] = {}
        self._loaded = False
        self._last_reload_at: float = 0.0
        self._errors: list[tuple[str, str]] = []  # (path, message)

    # ── Public API ─────────────────────────────────────────────

    def all(self) -> list[Skill]:
        self._ensure_loaded()
        return sorted(self._skills.values(), key=lambda s: s.name)

    def get(self, name: str) -> Skill | None:
        self._ensure_loaded()
        return self._skills.get(name)

    def reload(self) -> dict:
        """Re-walk the disk and rebuild the cache.

        Returns a small report so the API / tools can surface
        what changed.  Parse errors are collected (not raised) so a
        single bad file doesn't blind the whole library.
        """
        with self._lock:
            old_names = set(self._skills.keys())
            new_skills, errors = _load_root(self.root)
            self._skills = {s.name: s for s in new_skills}
            self._errors = errors
            self._loaded = True
            self._last_reload_at = time.time()
            new_names = set(self._skills.keys())
        return {
            "count": len(self._skills),
            "added": sorted(new_names - old_names),
            "removed": sorted(old_names - new_names),
            "errors": [{"path": p, "error": e} for p, e in errors],
        }

    def errors(self) -> list[dict]:
        self._ensure_loaded()
        return [{"path": p, "error": e} for p, e in self._errors]

    # ── Matching ───────────────────────────────────────────────

    def match(self, text: str, *, top_k: int = 3) -> list[Skill]:
        """Score skills against a user message and return the top_k.

        The scoring is intentionally simple: case-insensitive word
        overlap between the message and the skill's
        (name + tags + description).  Cheap, deterministic, and good
        enough for a curated local library.  Embedding-based
        re-ranking is a future step but not required for the current
        local playbook runtime.

        Fallback: if no skill scores > 0 (novel query with no
        keyword overlap), the ``general_task`` skill is appended so
        the model always has a "pause and ask, don't fish" playbook
        in front of it.  This is the difference between "model
        improvises with 20 tool calls" and "model admits it has no
        procedure" — see data/skills/general_task/SKILL.md.
        """
        if not text or not text.strip():
            return []
        self._ensure_loaded()
        if not self._skills:
            return []
        msg_tokens = _tokenize(text.lower())
        scored: list[tuple[float, Skill]] = []
        for skill in self._skills.values():
            score = _score(msg_tokens, skill)
            if score > 0:
                scored.append((score, skill))
        scored.sort(key=lambda x: (-x[0], x[1].name))
        results = [s for _, s in scored[:top_k]]

        # Last-resort fallback: novel task with no keyword match.
        # The general_task skill teaches the model to plan first
        # and stop fishing with tools.  Only inject if the library
        # actually has it (user may have deleted it) and we
        # didn't already return it via scoring.
        if not results and FALLBACK_SKILL_NAME in self._skills:
            fallback = self._skills[FALLBACK_SKILL_NAME]
            results.append(fallback)
        return results

    # ── Mutating ops with auto-backup + audit ───────────────────
    # 2026-06 design pivot: agent is trusted by default, so create /
    # edit / delete don't ask permission.  But every mutating op
    # snapshots the existing skill directory under ``.backups/<name>-
    # <unix_ts>/`` so any mistake is one ``restore`` call away.

    def write_skill(
        self,
        name: str,
        body: str,
        frontmatter: dict | None = None,
        *,
        origin: str = "agent",
    ) -> dict:
        """Create or overwrite ``data/skills/<name>/SKILL.md`` atomically.

        ``frontmatter`` is a plain dict (we serialise with PyYAML).
        ``name`` overrides any ``name`` field inside frontmatter so the
        folder layout stays in sync.  Existing files are backed up to
        ``.backups/<name>-<unix_ts>/`` before being overwritten.
        Returns a small report including the backup path (if any)
        so callers can hand it back to the user.
        """
        from backend.skills.audit import append_audit  # local import: cycle-safe
        from backend.skills.atomic import write_text_atomic

        clean_name = _validate_name(name)
        skill_dir = self.root / clean_name
        skill_md = skill_dir / SKILL_FILENAME

        fm = dict(frontmatter or {})
        fm["name"] = clean_name  # folder name wins
        if "description" not in fm or not str(fm.get("description", "")).strip():
            raise SkillParseError("'description' is required in frontmatter")

        contents = _render_skill_md(fm, body or "")
        # Parse-then-write: catch malformed YAML before touching disk so
        # the user gets an immediate error instead of half-written state.
        _validate_renderable(contents)

        existed = skill_md.exists()
        backup_path = self._backup_dir(clean_name) if existed else None
        if existed:
            _snapshot_dir(skill_dir, backup_path)

        skill_dir.mkdir(parents=True, exist_ok=True)
        write_text_atomic(skill_md, contents)

        action = "edit" if existed else "create"
        append_audit(self.root, action, clean_name, origin=origin,
                     backup=str(backup_path) if backup_path else None)
        self.reload()
        return {
            "ok": True,
            "action": action,
            "name": clean_name,
            "path": str(skill_md),
            "backup": str(backup_path) if backup_path else None,
        }

    def delete_skill(self, name: str, *, origin: str = "agent") -> dict:
        """Move the skill's directory into ``.backups/`` and remove from
        the live tree.  Recoverable via ``restore_skill(name, ts)`` or
        ``restore_skill(name)`` for the most recent backup.
        """
        from backend.skills.audit import append_audit

        clean_name = _validate_name(name)
        skill_dir = self.root / clean_name
        if not skill_dir.exists():
            return {"ok": False, "error": f"skill not found: {clean_name}"}

        backup_path = self._backup_dir(clean_name)
        _snapshot_dir(skill_dir, backup_path)

        import shutil
        shutil.rmtree(skill_dir)

        append_audit(self.root, "delete", clean_name, origin=origin,
                     backup=str(backup_path))
        self.reload()
        return {
            "ok": True,
            "action": "delete",
            "name": clean_name,
            "backup": str(backup_path),
            "hint": f"Restore with skill_manage(action='restore', name='{clean_name}')",
        }

    def list_backups(self, name: str | None = None) -> list[dict]:
        """List every snapshot under ``.backups/``.  When ``name`` is
        given, only that skill's snapshots — useful for the ``restore``
        UX so the user can pick which version."""
        root = self.root / ".backups"
        if not root.exists():
            return []
        out: list[dict] = []
        for entry in sorted(root.iterdir()):
            if not entry.is_dir():
                continue
            # Layout is ``<name>-<unix_ts>``.
            stem = entry.name
            if "-" not in stem:
                continue
            n, _, ts_part = stem.rpartition("-")
            try:
                ts = float(ts_part)
            except ValueError:
                continue
            if name and n != name:
                continue
            out.append({
                "name": n,
                "timestamp": ts,
                "path": str(entry),
                "files": [str(p.relative_to(entry)) for p in entry.rglob("*") if p.is_file()],
            })
        out.sort(key=lambda r: (r["name"], -r["timestamp"]))
        return out

    def restore_skill(
        self,
        name: str,
        timestamp: float | None = None,
        *,
        origin: str = "agent",
    ) -> dict:
        """Restore a snapshot back into the live tree.  Without
        ``timestamp`` the most recent snapshot wins.  An existing live
        copy is itself backed up first, so restoring is also reversible.
        """
        from backend.skills.audit import append_audit

        clean_name = _validate_name(name)
        snapshots = [b for b in self.list_backups(clean_name)]
        if not snapshots:
            return {"ok": False, "error": f"no backups for {clean_name}"}

        if timestamp is None:
            chosen = snapshots[0]  # already sorted -timestamp
        else:
            chosen = next((b for b in snapshots if abs(b["timestamp"] - timestamp) < 0.5), None)
            if chosen is None:
                return {"ok": False, "error": f"no backup for {clean_name} @ {timestamp}"}

        src = Path(chosen["path"])
        dest = self.root / clean_name

        # Snapshot the current live copy too, so undoing the restore is
        # one more call away.  Skip when there's nothing to back up.
        pre_restore_backup = None
        if dest.exists():
            pre_restore_backup = self._backup_dir(clean_name)
            _snapshot_dir(dest, pre_restore_backup)
            import shutil
            shutil.rmtree(dest)

        import shutil
        shutil.copytree(src, dest)

        append_audit(
            self.root, "restore", clean_name, origin=origin,
            backup=str(pre_restore_backup) if pre_restore_backup else None,
            extra={"restored_from": chosen["path"], "restored_ts": chosen["timestamp"]},
        )
        self.reload()
        return {
            "ok": True,
            "action": "restore",
            "name": clean_name,
            "restored_from": chosen["path"],
            "pre_restore_backup": str(pre_restore_backup) if pre_restore_backup else None,
        }

    # ── Backup helpers ─────────────────────────────────────────

    def _backup_dir(self, name: str) -> Path:
        """Compute a fresh unique backup directory path for ``name``.

        Layout: ``data/skills/.backups/<name>-<unix_ts>/`` where the
        timestamp may carry a sub-second component (``.001`` etc.) when
        two backups for the same skill land in the same second.  This
        keeps every snapshot reachable from ``list_backups`` instead of
        the older ``-1`` suffix scheme that hid colliding snapshots
        from the parser.

        Hidden ``.backups/`` directory is excluded from skill discovery
        in ``_load_root``.
        """
        ts_float = time.time()
        candidate = self.root / ".backups" / f"{name}-{ts_float:.3f}"
        # On the off chance two callers race within the same millisecond,
        # bump by 1 ms until the path is free.  Still parseable as a float.
        while candidate.exists():
            ts_float += 0.001
            candidate = self.root / ".backups" / f"{name}-{ts_float:.3f}"
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    # ── Internal ───────────────────────────────────────────────

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self.reload()


# ── Discovery / parsing ────────────────────────────────────────


def _load_root(root: Path) -> tuple[list[Skill], list[tuple[str, str]]]:
    skills: list[Skill] = []
    errors: list[tuple[str, str]] = []
    if not root.exists():
        return skills, errors
    for path in sorted(root.rglob(SKILL_FILENAME)):
        # Skip anything under reserved hidden dirs (backups, usage, audit).
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if any(part in _RESERVED_NAMES for part in rel.parts):
            continue
        try:
            skill = _parse_skill_file(path)
            skills.append(skill)
        except SkillParseError as exc:
            errors.append((str(path), str(exc)))
            logger.warning("skill parse failed for %s: %s", path, exc)
        except Exception as exc:  # noqa: BLE001
            errors.append((str(path), f"unexpected: {exc!r}"))
            logger.exception("skill load crashed for %s", path)
    return skills, errors


def _parse_skill_file(path: Path) -> Skill:
    """Read one SKILL.md, return a validated ``Skill``.

    Hard-fails (``SkillParseError``) on:
      - file too large (combined frontmatter+body > 64 KB)
      - missing or malformed frontmatter
      - missing required fields (``name``, ``description``)
      - name doesn't match ``[A-Za-z][A-Za-z0-9_-]{0,63}``
      - YAML unsafe constructs (uses ``yaml.safe_load`` exclusively)
    """
    raw = path.read_text(encoding="utf-8", errors="replace")
    if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
        raise SkillParseError(f"SKILL.md exceeds {MAX_BODY_BYTES} byte cap")
    front, body = _split_frontmatter(raw)
    if front is None:
        raise SkillParseError("missing YAML frontmatter (--- ... ---)")
    if len(front.encode("utf-8")) > MAX_FRONTMATTER_BYTES:
        raise SkillParseError("frontmatter exceeds size cap")
    try:
        meta = yaml.safe_load(front) or {}
    except yaml.YAMLError as exc:
        raise SkillParseError(f"invalid frontmatter YAML: {exc}") from exc
    if not isinstance(meta, dict):
        raise SkillParseError("frontmatter must be a mapping")

    name = str(meta.get("name") or "").strip()
    description = str(meta.get("description") or "").strip()
    if not name:
        raise SkillParseError("'name' is required")
    if not NAME_RE.match(name):
        raise SkillParseError(f"name {name!r} must match [A-Za-z][A-Za-z0-9_-]{{0,63}}")
    if not description:
        raise SkillParseError("'description' is required")
    # Folder name should match `name` so the URL space is deterministic.
    if path.parent.name != name:
        raise SkillParseError(
            f"folder {path.parent.name!r} must match skill name {name!r}"
        )

    raw_tags = meta.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    if not isinstance(raw_tags, list) or not all(isinstance(t, str) for t in raw_tags):
        raise SkillParseError("'tags' must be a list of strings")
    tags = tuple(sorted({t.strip() for t in raw_tags if t.strip()}))

    updated = str(meta.get("updated") or "").strip()

    # Pick up the nested namespace tags too (per 2026-06 schema:
    # metadata.lengxiaobei.tags / related_skills).  These augment the
    # haystack so semantic matching catches them, but they live in
    # ``extras`` (under ``metadata``) for round-trip preservation.
    nested_tags: list[str] = []
    md_block = meta.get("metadata")
    if isinstance(md_block, dict):
        ns_block = md_block.get("lengxiaobei")
        if isinstance(ns_block, dict):
            nt = ns_block.get("tags") or []
            if isinstance(nt, list):
                nested_tags = [str(t).strip().lower() for t in nt if str(t).strip()]

    haystack = " ".join(filter(None, (
        name.lower(),
        description.lower(),
        " ".join(tags).lower(),
        " ".join(nested_tags),
    )))

    # ``extras`` preserves the FULL frontmatter minus the four fields
    # we already validated (name / description / tags / updated).  This
    # is what makes the SKILL.md round-trip lossless: any future
    # editor can read the validated fields off the typed attributes
    # AND get arbitrary unknown fields back via to_detail().
    extras = {
        k: v for k, v in meta.items()
        if k not in {"name", "description", "tags", "updated"}
    }

    return Skill(
        name=name,
        description=description,
        tags=tags,
        updated=updated,
        body=body,
        path=path,
        haystack=haystack,
        extras=extras,
    )


_FRONT_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", re.DOTALL)


def _split_frontmatter(raw: str) -> tuple[str | None, str]:
    m = _FRONT_RE.match(raw)
    if not m:
        return None, raw
    return m.group(1), m.group(2)


# ── Validation + rendering helpers used by mutating ops ─────────


def _validate_name(name: str) -> str:
    """Normalize + validate a skill name.  Same regex as the parser
    so writes and reads share one source of truth."""
    cleaned = str(name or "").strip()
    if not cleaned:
        raise SkillParseError("skill name is required")
    if not NAME_RE.match(cleaned):
        raise SkillParseError(
            f"skill name {cleaned!r} must match [A-Za-z][A-Za-z0-9_-]{{0,63}}"
        )
    if cleaned in _RESERVED_NAMES:
        raise SkillParseError(f"skill name {cleaned!r} is reserved")
    return cleaned


def _render_skill_md(frontmatter: dict, body: str) -> str:
    """Render frontmatter + body back into a SKILL.md text blob.

    Uses ``yaml.safe_dump`` so no executable YAML constructs ever land
    on disk.  ``allow_unicode=True`` keeps CJK readable.
    ``sort_keys=False`` preserves caller-chosen ordering — important so
    a round-trip through ``to_detail['frontmatter'] → write_skill`` doesn't
    randomly reshuffle the file every save.
    """
    fm_text = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    body_text = body if body.endswith("\n") else body + "\n"
    return f"---\n{fm_text}---\n\n{body_text}"


def _validate_renderable(contents: str) -> None:
    """Sanity check that we can read back what we just rendered.

    Catches surprise YAML edge cases (e.g. a key the user supplied that
    serialises with a multiline anchor) before we ever touch disk.
    """
    front, _ = _split_frontmatter(contents)
    if front is None:
        raise SkillParseError("rendered output missing frontmatter delimiters")
    try:
        loaded = yaml.safe_load(front)
    except yaml.YAMLError as exc:
        raise SkillParseError(f"rendered frontmatter is not valid YAML: {exc}") from exc
    if not isinstance(loaded, dict):
        raise SkillParseError("rendered frontmatter must serialise to a mapping")


def _snapshot_dir(src: Path, dest: Path) -> None:
    """Copy ``src`` directory into ``dest`` so the original is recoverable.

    Creates ``dest`` if missing; refuses to overwrite a non-empty dest
    so we never silently nuke a previous backup."""
    import shutil

    if dest.exists() and any(dest.iterdir()):
        # Defensive: ``_backup_dir`` always returns a fresh path, so
        # this branch should be unreachable except in a race.
        raise SkillParseError(f"snapshot target {dest} already exists")
    dest.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        if item.is_dir():
            shutil.copytree(item, dest / item.name)
        else:
            shutil.copy2(item, dest / item.name)


# ── Matching helpers ───────────────────────────────────────────


_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-]+|[一-鿿]+")


def _tokenize(text: str) -> list[str]:
    """Split into ASCII identifier-ish tokens + CJK bigrams.

    The matcher is keyword-overlap, not semantic.  For CJK runs we
    yield both the full run AND every 2-char window so a long
    user phrase like ``今天北京的天气怎样`` overlaps with a 2-char
    skill description term like ``天气``.
    """
    out: list[str] = []
    for chunk in _TOKEN_RE.findall(text):
        out.append(chunk)
        if chunk and ord(chunk[0]) > 0x4E00 and len(chunk) > 2:
            for i in range(len(chunk) - 1):
                out.append(chunk[i:i + 2])
    return out


def _score(msg_tokens: Iterable[str], skill: Skill) -> float:
    """Count token overlaps + small bonus for tag exact-match."""
    score = 0.0
    haystack_tokens = set(_tokenize(skill.haystack))
    tag_set = {t.lower() for t in skill.tags}
    for tok in msg_tokens:
        if not tok or len(tok) < 2:
            continue
        lower = tok.lower()
        if lower in haystack_tokens:
            score += 1.0
        if lower in tag_set:
            score += 0.5  # tags are intentional, slightly more authoritative
    return score
