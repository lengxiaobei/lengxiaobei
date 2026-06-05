"""Tests for the local-doc lookup shortcut.

Failure mode the user hit in production (lengxiaobei trace 991d2f2a):

    [user]  提供下新架构的文档
    [assistant]  **理解：** 你想看重构后的新架构文档
                **计划：** 搜索桌面和项目目录中是否有新架构相关的文档
                **需要的输入：** 无
                让我搜索一下新架构文档：

The model said "search the desktop" when the project literally contains
``docs/ARCHITECTURE-2026-06-05.md`` and ``PARITY_ROADMAP.md``.  The
shortcut in ``_check_local_doc`` matches the user's request, and
``handle_message`` short-circuits straight to ``filesystem_read``
without going through the LLM loop.
"""

from __future__ import annotations

from backend.core.commander import Commander


# ── _check_local_doc ────────────────────────────────────────


def test_matches_new_architecture_doc():
    """The exact user query from the failure trace."""
    label, path = Commander._check_local_doc("提供下新架构的文档", "提供下新架构的文档")
    assert label is not None
    assert "ARCHITECTURE" in path
    assert path.endswith(".md")


def test_matches_architecture_doc_keyword():
    label, path = Commander._check_local_doc("看下架构文档", "看下架构文档")
    assert path is not None
    assert "ARCHITECTURE" in path


def test_matches_architecture_english():
    label, path = Commander._check_local_doc("show me the architecture doc", "show me the architecture doc")
    assert path is not None
    assert "ARCHITECTURE" in path


def test_matches_parity_roadmap():
    label, path = Commander._check_local_doc("parity 路线看一下", "parity 路线看一下")
    assert path == "PARITY_ROADMAP.md"


def test_matches_parity_roadmap_english():
    label, path = Commander._check_local_doc("show me the parity roadmap", "show me the parity roadmap")
    assert path == "PARITY_ROADMAP.md"


def test_matches_parity_path_literal():
    """If the user types the path name verbatim, that's a strong signal."""
    label, path = Commander._check_local_doc("PARITY_ROADMAP.md 给我看下", "PARITY_ROADMAP.md 给我看下")
    assert path == "PARITY_ROADMAP.md"


def test_matches_pivot_doc():
    label, path = Commander._check_local_doc("pivot 笔记给我看下", "pivot 笔记给我看下")
    assert path is not None
    assert "PIVOT" in path


def test_matches_skill_doc():
    label, path = Commander._check_local_doc("skill 系统说明", "skill 系统说明")
    assert path is not None
    assert "SKILL-REBOOT" in path


def test_does_not_match_next_plan_question():
    """"next plan 是什么" is a question about next plan, not a request
    for the doc.  The shortcut must NOT fire."""
    result = Commander._check_local_doc("next plan 是什么", "next plan 是什么")
    assert result is None


def test_does_not_fire_on_questions():
    """When the user is ASKING about the topic, the shortcut does NOT
    fire — the LLM should answer, not just paste the doc."""
    queries = [
        "parity 路线是什么",  # what is parity
        "架构 怎么走",  # how does arch go
        "新架构是哪些",  # which parts
        "skill 系统 怎么设计",  # how to design
        "parity 怎么样",  # how is parity going
    ]
    for q in queries:
        assert Commander._check_local_doc(q, q) is None, f"should not match question: {q}"


def test_does_not_fire_on_unrelated_query():
    queries = [
        "你好",
        "今天天气怎么样",
        "查一下系统状态",
        "跑一下 pytest",
    ]
    for q in queries:
        assert Commander._check_local_doc(q, q) is None, f"should not match unrelated: {q}"


def test_does_not_fire_on_unrelated_keyword_overlap():
    """Even with 'parity' in the text, a question should not short-circuit."""
    # Has both "parity" and "?" — question marker wins
    assert Commander._check_local_doc("parity 进度多少", "parity 进度多少") is None
    assert Commander._check_local_doc("parity 多少分", "parity 多少分") is None


# ── _plan integration ───────────────────────────────────────


def test_plan_returns_local_doc_lookup_intent():
    """_plan should return a local_doc_lookup plan when the query matches."""
    from backend.core.commander import TaskPlan
    cmd = Commander.__new__(Commander)  # bypass __init__ — only need _plan
    plan = cmd._plan("提供下新架构的文档", session_context="")
    assert plan.intent == "local_doc_lookup"
    assert plan.tool == "filesystem_read"
    assert "ARCHITECTURE" in plan.args["path"]


def test_plan_skips_shortcut_for_question():
    """Questions still go to chat (LLM loop)."""
    from backend.core.commander import TaskPlan
    cmd = Commander.__new__(Commander)
    plan = cmd._plan("parity 路线是什么", session_context="")
    assert plan.intent == "chat"


def test_plan_skips_shortcut_for_unrelated():
    from backend.core.commander import TaskPlan
    cmd = Commander.__new__(Commander)
    plan = cmd._plan("查一下系统状态", session_context="")
    assert plan.intent == "chat"


# ── _format_local_doc_reply ─────────────────────────────────


def test_format_local_doc_reply_with_content():
    cmd = Commander.__new__(Commander)
    body = cmd._format_local_doc_reply(
        user_text="提供下新架构的文档",
        label="架构文档(2026-06-05)",
        path="docs/ARCHITECTURE-2026-06-05.md",
        observation={"ok": True, "content": "# Title\n\nContent here."},
    )
    assert "架构文档" in body
    assert "ARCHITECTURE-2026-06-05.md" in body
    assert "Content here." in body
    assert "---" in body  # framing separators


def test_format_local_doc_reply_handles_error():
    cmd = Commander.__new__(Commander)
    body = cmd._format_local_doc_reply(
        user_text="parity 路线看一下",
        label="Parity 路线",
        path="PARITY_ROADMAP.md",
        observation={"error": "file not found: PARITY_ROADMAP.md"},
    )
    assert "失败" in body
    assert "PARITY_ROADMAP.md" in body
    assert "file not found" in body


def test_format_local_doc_reply_handles_empty_content():
    cmd = Commander.__new__(Commander)
    body = cmd._format_local_doc_reply(
        user_text="some query",
        label="X",
        path="x.md",
        observation={"ok": True, "content": ""},
    )
    assert "空文件" in body
