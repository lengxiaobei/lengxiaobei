"""Phase B acceptance — SKILL.md schema preservation.

The 2026-06 user ruling:

- ``description`` must be storable up to 1024 chars (UI truncates to
  200 for list display only).
- ``author`` / ``license`` MUST be parsed and surfaced, even though
  the UI does not require them on create.
- ``version`` / ``platforms`` MUST be preserved.
- ``metadata.lengxiaobei.*`` namespace MUST be preserved verbatim.
- ``prerequisites`` / ``required_environment_variables`` MUST be
  preserved verbatim (for future Phase D execution awareness, but
  not for any gating right now).
- Unknown frontmatter fields MUST round-trip through ``to_detail()``
  so an editor that loads + saves doesn't silently drop anything.

These tests pin those promises so future refactors can't quietly
break field round-tripping.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.skills.loader import (
    Skill,
    SkillLibrary,
    SkillParseError,
    _parse_skill_file,
)


_FULL_SKILL_MD = """\
---
name: full-schema-skill
description: >
  This description deliberately exceeds the UI 200-char display cap so
  we can prove the parser stores it in full.  It mentions city weather,
  forecast, temperature, and many other tokens to give the matcher
  enough signal — and to make sure no truncation happens at parse time.
  Keep going so the body crosses 200 characters comfortably.  Done.
version: 2.4.1
author: Test Author <test@example.com>
license: MIT
platforms: [linux, macos]
tags: [tdd, planning, weather]
updated: 2026-06-04
metadata:
  lengxiaobei:
    tags: [provenance-preserved, namespace-keeps-untouched]
    related_skills: [other-skill, sibling-skill]
  custom_third_party:
    arbitrary_field: still preserved verbatim
prerequisites:
  commands: [curl, jq]
  env_vars: [LEGACY_API_KEY]
required_environment_variables:
  - name: WEATHER_API_KEY
    prompt: "Enter your weather API key"
    help: "Sign up at https://example.com"
  - name: OPTIONAL_TOKEN
    optional: true
---

# Full Schema Skill

This is the body, which is also lossless.
"""


def _write_skill(tmp_path: Path, name: str, contents: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    fp = d / "SKILL.md"
    fp.write_text(contents, encoding="utf-8")
    return fp


# ── B.1: validated fields parse correctly ──────────────────────────


def test_minimal_skill_parses(tmp_path):
    """Bare minimum: name + description in a folder matching the name."""
    fp = _write_skill(tmp_path, "minimal", """\
---
name: minimal
description: tiny skill for the smoke test
---
# body
""")
    skill = _parse_skill_file(fp)
    assert skill.name == "minimal"
    assert skill.description == "tiny skill for the smoke test"
    assert skill.tags == ()
    assert skill.updated == ""
    assert skill.extras == {}


def test_full_schema_round_trip(tmp_path):
    """All declared fields parse, surface via to_detail, and the
    untouched namespaces (metadata.* / unknown frontmatter) remain
    accessible verbatim."""
    fp = _write_skill(tmp_path, "full-schema-skill", _FULL_SKILL_MD)
    skill = _parse_skill_file(fp)

    # Validated fields
    assert skill.name == "full-schema-skill"
    # description must be stored uncapped — the loader never truncates.
    assert len(skill.description) > 200
    assert "comfortably" in skill.description
    assert set(skill.tags) == {"tdd", "planning", "weather"}
    assert skill.updated == "2026-06-04"

    # Shortcut accessors
    assert skill.author == "Test Author <test@example.com>"
    assert skill.license == "MIT"
    assert skill.version == "2.4.1"
    assert skill.platforms == ("linux", "macos")

    # metadata.lengxiaobei.* preserved exactly
    assert skill.metadata.get("lengxiaobei", {}).get("tags") == [
        "provenance-preserved",
        "namespace-keeps-untouched",
    ]
    assert skill.metadata.get("lengxiaobei", {}).get("related_skills") == [
        "other-skill",
        "sibling-skill",
    ]
    # Unknown namespace preserved verbatim — this is the round-trip guarantee.
    assert (
        skill.metadata.get("custom_third_party", {}).get("arbitrary_field")
        == "still preserved verbatim"
    )

    # prerequisites preserved as raw dict
    assert skill.prerequisites == {
        "commands": ["curl", "jq"],
        "env_vars": ["LEGACY_API_KEY"],
    }

    # required_environment_variables preserved as raw list
    assert len(skill.required_environment_variables) == 2
    assert skill.required_environment_variables[0]["name"] == "WEATHER_API_KEY"
    assert skill.required_environment_variables[1].get("optional") is True


def test_to_detail_carries_full_frontmatter_for_round_trip(tmp_path):
    """``to_detail`` returns enough information to rebuild the SKILL.md
    on disk — the contract Phase D's skill_manage editor will depend on."""
    fp = _write_skill(tmp_path, "full-schema-skill", _FULL_SKILL_MD)
    skill = _parse_skill_file(fp)
    detail = skill.to_detail()

    # to_detail surfaces body, validated fields, AND a `frontmatter`
    # dict that an editor can serialise straight back to disk.
    assert "body" in detail
    assert "frontmatter" in detail
    fm = detail["frontmatter"]
    assert fm["name"] == "full-schema-skill"
    assert fm["version"] == "2.4.1"
    assert fm["author"].startswith("Test Author")
    assert fm["license"] == "MIT"
    assert fm["platforms"] == ["linux", "macos"]
    # Nested untouched
    assert fm["metadata"]["lengxiaobei"]["related_skills"] == [
        "other-skill",
        "sibling-skill",
    ]
    assert fm["metadata"]["custom_third_party"]["arbitrary_field"] == "still preserved verbatim"
    assert fm["prerequisites"]["commands"] == ["curl", "jq"]


def test_to_summary_surfaces_optional_badges(tmp_path):
    """List view should expose author/license/version/platforms so
    the UI can badge them without re-fetching the body."""
    fp = _write_skill(tmp_path, "full-schema-skill", _FULL_SKILL_MD)
    skill = _parse_skill_file(fp)
    summary = skill.to_summary()
    assert summary["author"].startswith("Test Author")
    assert summary["license"] == "MIT"
    assert summary["version"] == "2.4.1"
    assert summary["platforms"] == ["linux", "macos"]
    # Body NOT in summary — that's the whole point of the tier-1 view.
    assert "body" not in summary


def test_unknown_top_level_fields_preserved(tmp_path):
    """Even arbitrary top-level keys we don't know about must survive
    so collaborating tools (other agents, future hermes interop) can
    leave their breadcrumbs in our SKILL.md files."""
    fp = _write_skill(tmp_path, "unknown-keys", """\
---
name: unknown-keys
description: round-trip preservation test
exotic_top_level_key: keep me
another_unknown: [1, 2, 3]
---
# body
""")
    skill = _parse_skill_file(fp)
    assert skill.extras.get("exotic_top_level_key") == "keep me"
    assert skill.extras.get("another_unknown") == [1, 2, 3]


# ── Negative cases (still guarded — these are loader sanity, not policy) ──


def test_missing_name_raises(tmp_path):
    fp = _write_skill(tmp_path, "anywhere", """\
---
description: no name field
---
# body
""")
    with pytest.raises(SkillParseError):
        _parse_skill_file(fp)


def test_folder_name_must_match(tmp_path):
    fp = _write_skill(tmp_path, "actual-folder", """\
---
name: different-name
description: folder/name mismatch is a hard error
---
# body
""")
    with pytest.raises(SkillParseError):
        _parse_skill_file(fp)


# ── Library-level integration: real file round-trip ──


def test_library_discovers_and_serves_full_skill(tmp_path):
    """End-to-end: write a SKILL.md, build a SkillLibrary on top, then
    confirm get()/all() return the full skill with extras intact."""
    _write_skill(tmp_path, "full-schema-skill", _FULL_SKILL_MD)

    lib = SkillLibrary(tmp_path)
    skill = lib.get("full-schema-skill")
    assert skill is not None
    assert skill.author and skill.author.startswith("Test Author")
    assert (
        skill.metadata.get("custom_third_party", {}).get("arbitrary_field")
        == "still preserved verbatim"
    )
    assert any(
        rev.get("name") == "full-schema-skill"
        for rev in (s.to_summary() for s in lib.all())
    )
