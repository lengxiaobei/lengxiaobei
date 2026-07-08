"""Tests for the local-doc lookup shortcut.

Failure mode the user hit in production (lengxiaobei trace 991d2f2a):

    [user]  提供下新架构的文档
    [assistant]  **理解：** 你想看重构后的新架构文档
                **计划：** 搜索桌面和项目目录中是否有新架构相关的文档
                **需要的输入：** 无
                让我搜索一下新架构文档：

The model said "search the desktop" when the project literally contains
``docs/EXECUTION-KERNEL-REBUILD.md``.  The shortcut in ``check_local_doc``
matches the user's request, and
``handle_message`` short-circuits straight to ``filesystem_read``
without going through the LLM loop.
"""

from __future__ import annotations

from backend.core.commander import Commander
from backend.core.direct_turns import format_local_doc_reply, normalize_file_read_observation
from backend.core.local_doc_shortcuts import check_local_doc


# ── check_local_doc ─────────────────────────────────────────


def test_matches_new_architecture_doc():
    """The exact user query from the failure trace."""
    label, path = check_local_doc("提供下新架构的文档", "提供下新架构的文档")
    assert label is not None
    assert "EXECUTION-KERNEL-REBUILD" in path
    assert path.endswith(".md")


def test_matches_architecture_doc_keyword():
    label, path = check_local_doc("看下架构文档", "看下架构文档")
    assert path is not None
    assert "EXECUTION-KERNEL-REBUILD" in path


def test_matches_architecture_english():
    label, path = check_local_doc("show me the architecture doc", "show me the architecture doc")
    assert path is not None
    assert "EXECUTION-KERNEL-REBUILD" in path


def test_missing_shortcut_file_does_not_match():
    """A stale shortcut must not route the user to a deleted document."""
    shortcuts = [
        (
            "Missing Doc",
            "MISSING_DOC.md",
            ("missing doc",),
            ("看下",),
            ("missing doc",),
            ("show",),
        )
    ]
    assert check_local_doc("missing doc 看下", "missing doc 看下", shortcuts=shortcuts) is None


def test_matches_prune_audit_doc():
    label, path = check_local_doc("清理审计清单给我看下", "清理审计清单给我看下")
    assert path is not None
    assert "PRUNE-AUDIT" in path


def test_does_not_match_prune_question():
    """"项目边界是什么" is a question about the boundary, not a request
    for the doc.  The shortcut must NOT fire."""
    result = check_local_doc("项目边界是什么", "项目边界是什么")
    assert result is None


def test_does_not_fire_on_questions():
    """When the user is ASKING about the topic, the shortcut does NOT
    fire — the LLM should answer, not just paste the doc."""
    queries = [
        "架构 怎么走",  # how does arch go
        "新架构是哪些",  # which parts
        "清理审计 怎么做",  # how to audit/prune
    ]
    for q in queries:
        assert check_local_doc(q, q) is None, f"should not match question: {q}"


def test_does_not_fire_on_unrelated_query():
    queries = [
        "你好",
        "今天天气怎么样",
        "查一下系统状态",
        "跑一下 pytest",
    ]
    for q in queries:
        assert check_local_doc(q, q) is None, f"should not match unrelated: {q}"


def test_does_not_fire_on_unrelated_keyword_overlap():
    """Even with a known doc phrase in the text, a question should not short-circuit."""
    assert check_local_doc("清理审计进度多少", "清理审计进度多少") is None
    assert check_local_doc("执行内核多少分", "执行内核多少分") is None


# ── _plan integration ───────────────────────────────────────


def test_plan_returns_local_doc_lookup_intent():
    """_plan should return a local_doc_lookup plan when the query matches."""
    from backend.core.commander import TaskPlan
    cmd = Commander.__new__(Commander)  # bypass __init__ — only need _plan
    plan = cmd._plan("提供下新架构的文档", session_context="")
    assert plan.intent == "local_doc_lookup"
    assert plan.tool == "filesystem_read"
    assert "EXECUTION-KERNEL-REBUILD" in plan.args["path"]


def test_plan_skips_shortcut_for_question():
    """Questions must not dump a local document directly."""
    from backend.core.commander import TaskPlan
    cmd = Commander.__new__(Commander)
    plan = cmd._plan("执行内核是什么", session_context="")
    assert plan.intent != "local_doc_lookup"


def test_plan_skips_shortcut_for_unrelated():
    from backend.core.commander import TaskPlan
    cmd = Commander.__new__(Commander)
    plan = cmd._plan("随便聊点技术", session_context="")
    assert plan.intent == "chat"


def test_system_status_is_foreground_task_not_doc_shortcut():
    cmd = Commander.__new__(Commander)
    plan = cmd._plan("查一下系统状态", session_context="")

    assert plan.intent == "system_status"
    assert plan.tool == "system_status"


# ── _format_local_doc_reply ─────────────────────────────────


def test_format_local_doc_reply_with_content():
    body = format_local_doc_reply(
        user_text="提供下新架构的文档",
        label="执行内核重构方案",
        path="docs/EXECUTION-KERNEL-REBUILD.md",
        observation={"ok": True, "content": "# Title\n\nContent here."},
    )
    assert "执行内核重构方案" in body
    assert "EXECUTION-KERNEL-REBUILD.md" in body
    assert "Content here." in body
    assert "---" in body  # framing separators
    assert body.endswith("内容在上面。")
    assert "看完告诉我" not in body


def test_format_local_doc_reply_handles_error():
    body = format_local_doc_reply(
        user_text="看一下缺失文档",
        label="缺失文档",
        path="MISSING_DOC.md",
        observation={"error": "file not found: MISSING_DOC.md"},
    )
    assert "没成功" in body
    assert "MISSING_DOC.md" in body
    assert "file not found" in body
    assert "卡点：需要一个真实可读路径" in body
    assert "可以继续" not in body


def test_none_file_read_observation_becomes_blocked_readable_failure():
    observation = normalize_file_read_observation(None, path="MISSING_DOC.md")

    body = format_local_doc_reply(
        user_text="看一下缺失文档",
        label="缺失文档",
        path="MISSING_DOC.md",
        observation=observation,
    )

    assert "读「缺失文档」没成功" in body
    assert "MISSING_DOC.md" in body
    assert "文件不存在或不可读" in body
    assert "卡点：需要一个真实可读路径" in body


def test_format_local_doc_reply_handles_empty_content():
    body = format_local_doc_reply(
        user_text="some query",
        label="X",
        path="x.md",
        observation={"ok": True, "content": ""},
    )
    assert "空文件" in body
