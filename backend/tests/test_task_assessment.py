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


def test_simple_file_save_requires_verification_before_completion():
    contract = infer_task_contract("把这个保存成文件")

    assert contract.kind == "local_work"
    assert contract.requires_tools is True
    assert contract.artifact_expected is True
    assert contract.verification_required is True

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

    assert assessment.status == "completed_unverified"
    assert assessment.productive is True
    assert assessment.evidence.artifacts == ["/tmp/lengxiaobei-note.txt"]
    assert assessment.evidence.verification == []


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


def test_memory_search_records_query_and_result_evidence():
    contract = infer_task_contract("查一下聊天记录里我说过的八项原则")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "memory_search",
                "args": {"query": "八项原则"},
                "result": [
                    {
                        "type": "conversation",
                        "summary": "八项原则：架构先行、源头修复、砍掉半成品。",
                        "embedding": [0.1, 0.2],
                    }
                ],
            }
        ],
        "找到了八项原则。",
    )

    assert assessment.productive is True
    assert assessment.evidence.memory_queries == ["八项原则"]
    assert assessment.evidence.memory_results == [
        "八项原则：架构先行、源头修复、砍掉半成品。"
    ]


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


def test_failed_verification_command_blocks_required_artifact_work():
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
                "args": {"command": "test -s ~/Desktop/番茄钟/index.html"},
                "result": {"returncode": 1, "stdout": "", "stderr": "missing"},
            },
        ],
        "文件已经写入，但检查没有通过。",
    )

    assert assessment.status == "blocked"
    assert assessment.productive is True
    assert assessment.evidence.artifacts == ["~/Desktop/番茄钟/index.html"]
    assert assessment.evidence.commands_run == ["test -s ~/Desktop/番茄钟/index.html"]
    assert assessment.evidence.verification == []
    assert assessment.evidence.failures == ["shell_readonly: failed"]
    assert "检查没通过" in assessment.reason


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


def test_code_engineer_failed_verification_blocks_even_with_file_change():
    contract = infer_task_contract("修复 backend/core/commander.py 里的工具调用问题")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "code_engineer",
                "args": {"task": "修复 commander", "target_files": ["backend/core/commander.py"]},
                "result": {
                    "ok": False,
                    "files_changed": ["backend/core/commander.py"],
                    "verification": {
                        "ok": False,
                        "checks": [
                            {
                                "name": "后端测试",
                                "result": {
                                    "ok": False,
                                    "returncode": 1,
                                    "stderr": "1 failed",
                                },
                            }
                        ],
                    },
                    "error": "backend tests failed",
                },
            }
        ],
        "没改成：检查没过。",
    )

    assert assessment.status == "blocked"
    assert assessment.productive is True
    assert assessment.evidence.files_changed == ["backend/core/commander.py"]
    assert assessment.evidence.verification == []
    assert assessment.evidence.failures == ["代码任务改动后检查没通过"]
    assert "检查没通过" in assessment.reason


def test_code_engineer_timeout_failure_is_humanized():
    contract = infer_task_contract("清理静态意图路由")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "code_engineer",
                "args": {"task": "清理静态意图路由"},
                "result": {"error": "tool code_engineer timed out after 30.0s"},
            }
        ],
        "没改成：代码修改工具超时，任务没有真正改成；需要把目标拆小后重试。",
    )

    assert assessment.status == "blocked"
    assert assessment.evidence.failures == ["代码修改工具超时，任务没有真正改成"]
    assert "code_engineer" not in " ".join(assessment.evidence.failures)
    assert "timed out" not in " ".join(assessment.evidence.failures)


def test_code_engineer_target_files_are_not_changed_evidence():
    contract = infer_task_contract("修复 backend/core/commander.py 里的工具调用问题")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "code_engineer",
                "args": {"task": "修复 commander"},
                "result": {
                    "ok": False,
                    "target_files": ["backend/core/commander.py"],
                    "error": "code_engineer produced no edit/write file changes",
                },
            }
        ],
        "没改成：没有产生真实源码改动。",
    )

    assert assessment.status == "blocked"
    assert assessment.evidence.files_changed == []
    assert assessment.evidence.artifacts == []
    assert assessment.evidence.failures == ["代码任务没有产生真实源码改动"]


def test_code_engineer_failed_self_report_write_is_not_artifact_evidence():
    contract = infer_task_contract("修复 backend/core/commander.py 里的工具调用问题")
    assessment = assess_task_result(
        contract,
        [
            {
                "tool": "code_engineer",
                "args": {"task": "修复 commander"},
                "result": {
                    "ok": False,
                    "iterations": [
                        {
                            "execution": [
                                {
                                    "action": "write",
                                    "file": "data/autonomy/code_snapshot.md",
                                    "ok": False,
                                    "error": "self-report artifacts are not valid code work",
                                }
                            ]
                        }
                    ],
                    "error": "code_engineer produced no edit/write file changes",
                },
            }
        ],
        "没改成：没有产生真实源码改动。",
    )

    assert assessment.status == "blocked"
    assert assessment.evidence.files_changed == []
    assert assessment.evidence.artifacts == []
    assert assessment.evidence.failures == ["代码任务没有产生真实源码改动"]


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
