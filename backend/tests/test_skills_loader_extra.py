"""Additional skill loader edge cases — matcher boundaries, reserved
folders, lossless frontmatter round-trip."""

from __future__ import annotations

from pathlib import Path

from backend.skills.loader import SkillLibrary


def _write(root: Path, name: str, body: str = "# body", **fm) -> Path:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", "description: x"]
    for k, v in fm.items():
        if isinstance(v, list):
            v = "[" + ", ".join(str(x) for x in v) + "]"
        lines.append(f"{k}: {v}")
    lines += ["---", ""]
    p = folder / "SKILL.md"
    p.write_text("\n".join(lines) + "\n" + body, encoding="utf-8")
    return p


def test_library_ignores_reserved_directories(tmp_path):
    """Hidden and reserved directories must never load as skills."""
    _write(tmp_path, "real")
    # Looks like a skill but lives under a hidden dir.
    (tmp_path / ".old_sidecar").mkdir()
    (tmp_path / ".old_sidecar" / "fake").mkdir()
    (tmp_path / ".old_sidecar" / "fake" / "SKILL.md").write_text(
        "---\nname: fake\ndescription: should be ignored\n---\nbody\n"
    )
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "fake2").mkdir()
    (tmp_path / "node_modules" / "fake2" / "SKILL.md").write_text(
        "---\nname: fake2\ndescription: should also be ignored\n---\nbody\n"
    )
    lib = SkillLibrary(tmp_path)
    names = [s.name for s in lib.all()]
    assert names == ["real"]


def test_library_get_returns_none_for_missing(tmp_path):
    lib = SkillLibrary(tmp_path)
    assert lib.get("nonexistent") is None


def test_match_empty_string_returns_empty(tmp_path):
    _write(tmp_path, "any")
    lib = SkillLibrary(tmp_path)
    assert lib.match("") == []
    assert lib.match("   ") == []


def test_match_ranks_higher_score_first(tmp_path):
    _write(tmp_path, "weather", tags=["weather", "天气"])
    _write(tmp_path, "calendar", tags=["calendar"])
    lib = SkillLibrary(tmp_path)
    hits = lib.match("今天天气如何")
    assert hits[0].name == "weather"


def test_reload_picks_up_brand_new_file(tmp_path):
    lib = SkillLibrary(tmp_path)
    assert lib.all() == []
    _write(tmp_path, "fresh")
    report = lib.reload()
    assert "fresh" in report["added"]
    assert any(s.name == "fresh" for s in lib.all())


def test_lossless_frontmatter_extras_survive(tmp_path):
    folder = tmp_path / "rich"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\n"
        "name: rich\n"
        "description: x\n"
        "tags: [a]\n"
        "author: alice\n"
        "license: MIT\n"
        "version: '1.2.3'\n"
        "platforms: [linux, macos]\n"
        "metadata:\n"
        "  lengxiaobei:\n"
        "    tier: 1\n"
        "---\n"
        "body\n"
    )
    lib = SkillLibrary(tmp_path)
    skill = lib.get("rich")
    assert skill is not None
    assert skill.author == "alice"
    assert skill.license == "MIT"
    assert skill.version == "1.2.3"
    assert skill.platforms == ("linux", "macos")
    assert skill.metadata == {"lengxiaobei": {"tier": 1}}
    detail = skill.to_detail()
    assert detail["frontmatter"]["author"] == "alice"
    assert detail["frontmatter"]["metadata"]["lengxiaobei"]["tier"] == 1
