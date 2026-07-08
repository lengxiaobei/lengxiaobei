from __future__ import annotations

from backend.core.task_assessment import assess_task_result
from backend.core.task_interpreter import infer_task_contract


def test_reading_local_document_does_not_expect_new_artifact():
    contract = infer_task_contract("看下桌面上的文档")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is False
    assert contract.verification_required is False

    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "filesystem_read",
                "args": {"path": "/Users/panhao/Desktop/a.md"},
                "result": {"ok": True, "content": "hello"},
            },
        ],
        "读完了",
    )

    assert assessment.status == "completed"
    assert assessment.productive is True
    assert assessment.evidence.files_read == ["/Users/panhao/Desktop/a.md"]


def test_simple_file_save_does_not_require_extra_verification():
    contract = infer_task_contract("把这个保存成文件")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is True
    assert contract.verification_required is False

    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "filesystem_write",
                "args": {"path": "/tmp/lengxiaobei-note.txt"},
                "result": {"ok": True, "path": "/tmp/lengxiaobei-note.txt"},
            },
        ],
        "保存好了",
    )

    assert assessment.status == "completed"
    assert assessment.productive is True
    assert assessment.evidence.artifacts == ["/tmp/lengxiaobei-note.txt"]


def test_assessment_marks_action_without_tools_as_stalled():
    contract = infer_task_contract("帮我做一个番茄钟网页工具")
    assessment = assess_task_result(contract, [], "可以，我来做")

    assert assessment.status == "stalled"
    assert assessment.productive is False
    assert "no tool" in assessment.reason


def test_assessment_marks_plain_repetition_blocker_as_blocked():
    contract = infer_task_contract("查一下今天最新 AI 资讯")
    assessment = assess_task_result(
        contract,
        [{"tool": "web_search", "args": {"query": "AI 最新资讯"}, "result": {"ok": True}}],
        "这轮卡在重复动作上，已经停止继续重复。",
    )

    assert assessment.status == "blocked"
    assert assessment.productive is False


def test_assessment_accepts_artifact_with_verification():
    contract = infer_task_contract("帮我做一个番茄钟网页工具")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "filesystem_write",
                "args": {"path": "~/Desktop/番茄钟/index.html"},
                "result": {"ok": True, "path": "~/Desktop/番茄钟/index.html"},
            },
            {
                "tool": "shell_readonly",
                "args": {"command": "python3 scripts/check_python_syntax.py backend"},
                "result": {"returncode": 0, "stdout": "", "stderr": ""},
            },
        ],
        "做好了",
    )

    assert assessment.status == "completed"
    assert assessment.productive is True
    assert "~/Desktop/番茄钟/index.html" in assessment.evidence.artifacts
    assert assessment.evidence.verification


def test_assessment_rejects_code_mutation_without_file_change():
    contract = infer_task_contract("帮我修复 ChatPage 的按钮样式")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "code_search",
                "args": {"pattern": "ChatPage"},
                "result": {"ok": True, "matches": []},
            },
            {
                "tool": "shell_exec",
                "args": {"command": "npm run check"},
                "result": {"returncode": 0, "stdout": "ok", "stderr": ""},
            },
        ],
        "检查通过",
    )

    assert assessment.status == "incomplete"
    assert assessment.productive is True
    assert "no created/changed file" in assessment.reason


def test_assessment_treats_repeated_tool_loop_reply_as_blocked():
    contract = infer_task_contract("查一下今天最新 AI 资讯")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "web_search",
                "args": {"query": "2026 AI 最新资讯"},
                "result": {"ok": True, "results": "1. example | https://example.com"},
            }
        ],
        "工具调用陷入重复：工具 web_fetch 已被调用 4 次，请换一种方法或直接给出答案。",
    )

    assert assessment.status == "blocked"
    assert assessment.productive is False


def test_microtask_tools_do_not_count_as_product_evidence():
    contract = infer_task_contract("帮我做一个番茄钟网页工具")

    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "microtask_create",
                "args": {"target_file": "frontend/public/autonomy-demo/pomodoro.html"},
                "result": {"ok": True, "task_id": "t1"},
            },
            {
                "tool": "microtask_run",
                "args": {"task_id": "t1"},
                "result": {"ok": True, "action": "passed", "test_status": "passed"},
            },
            {
                "tool": "microtask_preview",
                "args": {"task_id": "t1"},
                "result": {
                    "ok": True,
                    "path": "frontend/public/autonomy-demo/pomodoro.html",
                    "preview_kind": "html",
                },
            },
        ],
        "我已经做出一版，并放进待审核闭环了。",
    )

    assert assessment.status == "stalled"
    assert assessment.productive is False
    assert assessment.evidence.tools_used == []
    assert assessment.evidence.artifacts == []
    assert assessment.evidence.verification == []
