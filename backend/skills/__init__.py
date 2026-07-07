"""SKILL.md package — Hermes-style local playbooks.

This is the only active skill system.  The old YAML/SQLite step executor was
removed; see ``loader.py`` for the current schema and runtime.
"""

from backend.skills.loader import (
    FALLBACK_SKILL_NAME,
    MAX_BODY_BYTES,
    MAX_FRONTMATTER_BYTES,
    SKILL_FILENAME,
    Skill,
    SkillLibrary,
    SkillParseError,
)

__all__ = [
    "FALLBACK_SKILL_NAME",
    "MAX_BODY_BYTES",
    "MAX_FRONTMATTER_BYTES",
    "SKILL_FILENAME",
    "Skill",
    "SkillLibrary",
    "SkillParseError",
]
