"""Tests for the SKILL.md library loader + matcher."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from backend.skills.loader import (
    NAME_RE,
    Skill,
    SkillLibrary,
    SkillParseError,
    _parse_skill_file,
    _tokenize,
)


def _write_skill(root: Path, name: str, body: str = "Body.", **frontmatter):
    fm = ["---"]
    for k, v in {"name": name, "description": "desc"}.items():
        fm.append(f"{k}: {v}")
    for k, v in frontmatter.items():
        if isinstance(v, list):
            v = "[" + ", ".join(v) + "]"
        fm.append(f"{k}: {v}")
    fm += ["---", ""]
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    folder.joinpath("SKILL.md").write_text("\n".join(fm) + "\n" + body, encoding="utf-8")
    return folder / "SKILL.md"


# ── parse ─────────────────────────────────────────────────────


def test_parse_minimal_skill(tmp_path):
    p = _write_skill(tmp_path, "weather", body="# How To\nfetch ...\n")
    skill = _parse_skill_file(p)
    assert skill.name == "weather"
    assert skill.description == "desc"
    assert skill.body.startswith("# How To")


def test_parse_requires_frontmatter(tmp_path):
    p = tmp_path / "w" / "SKILL.md"
    p.parent.mkdir()
    p.write_text("just markdown body, no frontmatter\n")
    with pytest.raises(SkillParseError, match="frontmatter"):
        _parse_skill_file(p)


def test_parse_rejects_missing_name(tmp_path):
    p = tmp_path / "x" / "SKILL.md"
    p.parent.mkdir()
    p.write_text("---\ndescription: hi\n---\nbody\n")
    with pytest.raises(SkillParseError, match="name"):
        _parse_skill_file(p)


def test_parse_rejects_bad_name(tmp_path):
    p = tmp_path / "../escape" / "SKILL.md"
    # Just use a valid path but invalid name field
    p = tmp_path / "weird" / "SKILL.md"
    p.parent.mkdir()
    p.write_text("---\nname: 1starts-digit\ndescription: x\n---\nbody\n")
    with pytest.raises(SkillParseError, match="must match"):
        _parse_skill_file(p)


def test_parse_rejects_folder_name_mismatch(tmp_path):
    p = tmp_path / "foo" / "SKILL.md"
    p.parent.mkdir()
    p.write_text("---\nname: bar\ndescription: x\n---\nbody\n")
    with pytest.raises(SkillParseError, match="folder"):
        _parse_skill_file(p)


def test_parse_rejects_oversize_body(tmp_path):
    p = tmp_path / "big" / "SKILL.md"
    p.parent.mkdir()
    big = "---\nname: big\ndescription: x\n---\n" + ("x" * 200_000)
    p.write_text(big)
    with pytest.raises(SkillParseError, match="byte cap"):
        _parse_skill_file(p)


def test_parse_normalises_tags(tmp_path):
    p = _write_skill(tmp_path, "weather", tags=["weather", "WEB", "weather"])
    skill = _parse_skill_file(p)
    assert skill.tags == ("WEB", "weather")  # sorted, deduped


def test_parse_uses_safe_yaml(tmp_path):
    """Reject YAML constructs that would execute code via !!python/object."""
    p = tmp_path / "evil" / "SKILL.md"
    p.parent.mkdir()
    p.write_text(
        "---\nname: evil\ndescription: x\nbad: !!python/object/apply:os.system [\"echo pwned\"]\n---\nbody\n"
    )
    with pytest.raises(SkillParseError):
        _parse_skill_file(p)


# ── library ───────────────────────────────────────────────────


def test_library_lazy_load(tmp_path):
    _write_skill(tmp_path, "a")
    _write_skill(tmp_path, "b")
    lib = SkillLibrary(tmp_path)
    items = lib.all()
    names = [s.name for s in items]
    assert names == ["a", "b"]


def test_library_reload_picks_up_new_file(tmp_path):
    lib = SkillLibrary(tmp_path)
    lib.all()  # initial load (empty)
    _write_skill(tmp_path, "new")
    report = lib.reload()
    assert report["count"] == 1
    assert "new" in report["added"]


def test_library_records_errors_per_file(tmp_path):
    _write_skill(tmp_path, "good")
    bad = tmp_path / "broken" / "SKILL.md"
    bad.parent.mkdir()
    bad.write_text("not valid frontmatter\n")
    lib = SkillLibrary(tmp_path)
    skills = lib.all()
    assert [s.name for s in skills] == ["good"]
    errs = lib.errors()
    assert len(errs) == 1
    assert "frontmatter" in errs[0]["error"]


# ── matcher ───────────────────────────────────────────────────


def test_match_returns_skill_with_matching_keyword(tmp_path):
    # description must mention the CJK term we want to match on — the
    # matcher is keyword-overlap, not bilingual semantic.
    fm = ["---", "name: weather", "description: 查询天气 / weather lookup", "tags: [weather, 天气]", "---", ""]
    (tmp_path / "weather").mkdir()
    (tmp_path / "weather" / "SKILL.md").write_text("\n".join(fm) + "# w\n")
    (tmp_path / "calendar").mkdir()
    (tmp_path / "calendar" / "SKILL.md").write_text(
        "---\nname: calendar\ndescription: 日程 / calendar\ntags: [calendar, 日程]\n---\n# c\n"
    )
    lib = SkillLibrary(tmp_path)
    hits = lib.match("今天北京的天气怎样")
    assert hits and hits[0].name == "weather"


def test_match_returns_empty_for_no_overlap(tmp_path):
    _write_skill(tmp_path, "weather", tags=["weather"])
    lib = SkillLibrary(tmp_path)
    assert lib.match("帮我写一首诗") == []


def test_match_does_not_substring_match_short_ascii_tokens(tmp_path):
    fm = [
        "---",
        "name: weather",
        "description: 查询天气 / weather lookup",
        "tags: [weather, daily]",
        "---",
        "",
    ]
    (tmp_path / "weather").mkdir()
    (tmp_path / "weather" / "SKILL.md").write_text("\n".join(fm) + "# w\n")
    lib = SkillLibrary(tmp_path)

    assert lib.match("帮我查今天最新的 AI 资讯") == []


def test_match_respects_top_k(tmp_path):
    _write_skill(tmp_path, "a", tags=["common"])
    _write_skill(tmp_path, "b", tags=["common"])
    _write_skill(tmp_path, "c", tags=["common"])
    lib = SkillLibrary(tmp_path)
    hits = lib.match("common", top_k=2)
    assert len(hits) == 2


# ── helpers ───────────────────────────────────────────────────


def test_tokenize_handles_cjk_and_ascii():
    toks = _tokenize("帮我查询 北京 weather forecast")
    assert "北京" in toks or "帮我查询" in toks
    assert "weather" in toks
    assert "forecast" in toks


def test_name_regex_only_accepts_safe_ids():
    assert NAME_RE.match("weather")
    assert NAME_RE.match("calendar_v2")
    assert NAME_RE.match("project-alpha")
    assert not NAME_RE.match("../etc")
    assert not NAME_RE.match("1starts-digit")
    assert not NAME_RE.match("空格 not ok")
