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
# Directories under data/skills/ that should never be treated as skill folders.
# Hidden directories are skipped generically so old sidecars and backups do not
# become prompt playbooks.
_RESERVED_NAMES = frozenset({"node_modules"})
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
    frontmatter key in ``extras`` so prompt/context consumers do not
    silently drop ``author``, ``license``, ``version``, ``platforms``,
    ``prerequisites``,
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
        # Skip anything under reserved or hidden dirs.
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if any(part in _RESERVED_NAMES or part.startswith(".") for part in rel.parts):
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
    # keeps parsed SKILL.md data lossless for context/debug consumers:
    # callers can read the validated fields off the typed attributes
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
