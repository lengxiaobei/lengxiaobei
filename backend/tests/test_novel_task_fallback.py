"""Regression tests for novel-task handling.

These guard the failure mode where the user asks something the agent
has no procedure for and the model improvises with 20 tool calls.
The fix has three parts; each one needs a test so a refactor can't
silently drop it.

  1. ``SkillLibrary.match`` falls back to ``general_task`` when no
     skill scores positively.  This is what gets the right playbook
     in front of the model on the FIRST round.
  2. The system prompt explicitly bans blind tool-calling when the
     user has already pasted the data.  (See
     ``test_self_referential_prompt.py`` for the prompt tests.)
  3. ``Commander._run_llm_loop_inner`` detects the "model jumped
     straight to 2+ tool calls with no reasoning text" pattern and
     forces a plan-first round before letting tools run.
"""

from __future__ import annotations

from backend.skills import FALLBACK_SKILL_NAME
from backend.skills.loader import SkillLibrary


# ── 1. matcher fallback ────────────────────────────────────────


def _write_skill(root, name, description, tags, body="# body"):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"name: {name}",
        f"description: {description}",
        f"tags: [{', '.join(tags)}]",
        "---",
        "",
        body,
    ]
    (folder / "SKILL.md").write_text("\n".join(lines), encoding="utf-8")


def test_match_returns_fallback_skill_for_novel_query(tmp_path):
    """The user query is '看看这些东西有用没有' — no keyword in any
    skill's name/tags/description.  The matcher MUST still surface
    ``general_task`` so the model has a 'pause and ask' playbook
    instead of improvising."""
    # The fallback skill is shipped in data/skills/.  We test the
    # library against the *real* data dir to make sure the shipped
    # skill exists and gets matched.
    import os
    real_root = os.path.join(
        os.path.dirname(__file__), "..", "..", "data", "skills"
    )
    lib = SkillLibrary(real_root)
    assert lib.reload() is not None  # force load
    # Novel query — no keyword overlap with weather/general_task tags.
    hits = lib.match("看看这些东西有用没有")
    names = [s.name for s in hits]
    assert FALLBACK_SKILL_NAME in names, (
        f"novel query must surface {FALLBACK_SKILL_NAME}, got {names}"
    )


def test_match_uses_real_keyword_first(tmp_path):
    """Keyword match still wins: weather query must return weather,
    not the general fallback.  This guards against the fallback
    over-shadowing real skills."""
    real_root = (
        __import__("pathlib").Path(__file__).parent.parent.parent
        / "data" / "skills"
    )
    lib = SkillLibrary(real_root)
    lib.reload()
    hits = lib.match("北京今天天气怎么样")
    assert hits, "weather query should match the weather skill"
    assert hits[0].name == "weather"


def test_ai_news_query_does_not_match_weather_skill(tmp_path):
    real_root = (
        __import__("pathlib").Path(__file__).parent.parent.parent
        / "data" / "skills"
    )
    lib = SkillLibrary(real_root)
    lib.reload()

    hits = lib.match("帮我查今天最新的 AI 资讯，挑 5 条值得关注的")
    names = [s.name for s in hits]

    assert "weather" not in names


def test_match_fallback_skipped_when_already_in_results(tmp_path):
    """If the user query happens to mention a tag from the fallback
    skill (e.g. 'plan this for me'), the fallback is matched normally
    and the post-score fallback path doesn't double-add it."""
    folder = tmp_path / "general_task"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: general_task\ndescription: x\ntags: [plan]\n---\nbody\n"
    )
    lib = SkillLibrary(tmp_path)
    lib.reload()
    hits = lib.match("plan this for me")
    names = [s.name for s in hits]
    # Exactly one — fallback path didn't double-insert.
    assert names.count("general_task") == 1
