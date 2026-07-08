from __future__ import annotations

import asyncio
import logging

from backend.core.agent_types import AgentConfig
from backend.core.code_tasks import format_code_engineer_reply
from backend.core.commander import Commander
from backend.core.task_assessment import assess_task_result
from backend.core.task_interpreter import infer_task_contract
from backend.tests.helpers import CodeEngineerDispatcherStub, MemoryStub
from backend.tools.builtin.code_engineer import CodeEngineer, CodeTask, search_files


def test_code_search_uses_current_filesystem_path_resolver(tmp_path) -> None:
    target = tmp_path / "hello.py"
    target.write_text("def hello():\n    return 'world'\n", encoding="utf-8")

    result = search_files("hello", path=".", root=tmp_path)

    assert result["total"] >= 1
    assert any("hello.py" in item["file"] for item in result["matches"])


def test_code_engineer_fails_without_concrete_plan_and_writes_no_report(tmp_path) -> None:
    async def fake_llm(prompt: str) -> str:
        return "I will think about it."

    engineer = CodeEngineer(tmp_path, fake_llm)
    result = asyncio.run(engineer.execute(CodeTask("fix the project")))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert "No executable code plan" in result["summary"]
    assert not (tmp_path / "data/autonomy/code_snapshot.md").exists()


def test_code_engineer_skips_verification_for_read_only_plan(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")

    async def fake_llm(prompt: str) -> str:
        return """
[
  {"action": "read", "file": "app.py", "reason": "inspect"},
  {"action": "run", "command": ["python3", "scripts/check_python_syntax.py", "backend"], "reason": "verify"}
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)
    verify_called = False

    def fail_if_called():
        nonlocal verify_called
        verify_called = True
        raise AssertionError("read-only plans must not run project verification")

    engineer._verify = fail_if_called

    result = asyncio.run(engineer.execute(CodeTask("fix VALUE", target_files=["app.py"], max_iterations=1)))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert result["iterations"][0]["verification"]["stage"] == "skipped_no_changes"
    assert "no edit/write file changes" in result["iterations"][0]["verification"]["error"]
    assert "no edit/write file changes" in result["error"]
    assert verify_called is False
    assert source.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_code_engineer_retries_after_no_change_plan_and_then_verifies(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    calls = {"plan": 0, "verify": 0}

    async def fake_llm(prompt: str) -> str:
        calls["plan"] += 1
        if calls["plan"] == 1:
            return """
[
  {"action": "read", "file": "app.py", "reason": "inspect"}
]
"""
        assert "no edit/write file changes" in prompt
        return """
[
  {
    "action": "edit",
    "file": "app.py",
    "old_string": "VALUE = 1",
    "new_string": "VALUE = 2",
    "reason": "apply fix"
  }
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)

    def fake_verify():
        calls["verify"] += 1
        return {"ok": True, "stage": "project_checks", "checks": []}

    engineer._verify = fake_verify

    result = asyncio.run(engineer.execute(CodeTask("fix VALUE", target_files=["app.py"], max_iterations=2)))

    assert result["ok"] is True
    assert result["files_changed"] == ["app.py"]
    assert calls == {"plan": 2, "verify": 1}
    assert result["iterations"][0]["verification"]["stage"] == "skipped_no_changes"
    assert result["iterations"][1]["verification"]["stage"] == "project_checks"
    assert source.read_text(encoding="utf-8") == "VALUE = 2\n"


def test_code_engineer_repairs_non_json_plan_once(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    prompts: list[str] = []

    async def fake_llm(prompt: str) -> str:
        prompts.append(prompt)
        if len(prompts) == 1:
            return "我会先分析一下。"
        assert "previous response was not a json execution plan" in prompt.lower()
        return """
[
  {
    "action": "edit",
    "file": "app.py",
    "old_string": "VALUE = 1",
    "new_string": "VALUE = 2",
    "reason": "apply fix"
  }
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)
    engineer._verify = lambda: {"ok": True, "stage": "project_checks", "checks": []}

    result = asyncio.run(engineer.execute(CodeTask("fix VALUE", target_files=["app.py"], max_iterations=1)))

    assert result["ok"] is True
    assert result["files_changed"] == ["app.py"]
    assert len(prompts) == 2
    assert source.read_text(encoding="utf-8") == "VALUE = 2\n"


def test_code_engineer_context_for_target_files_stays_compact(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text("A" * 3000, encoding="utf-8")

    engineer = CodeEngineer(tmp_path, lambda prompt: "[]")

    context = engineer._gather_context("fix app", ["app.py"])

    assert "--- app.py ---" in context
    assert "A" * 260 in context
    assert "A" * 901 not in context


def test_code_engineer_context_includes_marker_neighborhood(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text(
        "\n".join([
            "HEADER = 1",
            *(f"noise_{index} = '{'x' * 180}'" for index in range(80)),
            "def reply_behavior_prompt():",
            "    return 'work partner prompt'",
            "TAIL = 2",
        ]),
        encoding="utf-8",
    )

    engineer = CodeEngineer(tmp_path, lambda prompt: "[]")

    context = engineer._gather_context("fix reply behavior", ["app.py"])

    assert "HEADER = 1" in context
    assert "def reply_behavior_prompt" in context
    assert "work partner prompt" in context
    assert len(context) < 1200


def test_code_engineer_context_markers_do_not_embed_reply_quality_phrase_table() -> None:
    markers = CodeEngineer._context_markers("修复 `build_chat_turn_system_prompt` 的回复质量")

    assert "build_chat_turn_system_prompt" in markers
    assert "工作搭子" not in markers
    assert "回复都回复不好" not in markers


def test_code_engineer_plan_accepts_path_alias_for_file(tmp_path) -> None:
    engineer = CodeEngineer(tmp_path, lambda prompt: "[]")

    steps = engineer._parse_plan('[{"action": "read", "path": "app.py", "reason": "inspect"}]')

    assert len(steps) == 1
    assert steps[0].file == "app.py"


def test_code_engineer_rejects_self_report_artifact_writes(tmp_path) -> None:
    async def fake_llm(prompt: str) -> str:
        return """
[
  {
    "action": "write",
    "file": "data/autonomy/code_snapshot.md",
    "new_string": "# report only",
    "reason": "summarize"
  }
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)
    engineer._verify = lambda: (_ for _ in ()).throw(AssertionError("self-report writes must not run verification"))

    result = asyncio.run(engineer.execute(CodeTask("fix the project", max_iterations=1)))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert not (tmp_path / "data/autonomy/code_snapshot.md").exists()
    assert result["iterations"][0]["verification"]["stage"] == "skipped_no_changes"
    assert "no edit/write file changes" in result["error"]
    assert result["iterations"][0]["execution"][0]["ok"] is False
    assert "self-report artifacts" in result["iterations"][0]["execution"][0]["error"]


def test_code_engineer_rejects_self_report_artifact_edits(tmp_path) -> None:
    report = tmp_path / "data/autonomy/audit.jsonl"
    report.parent.mkdir(parents=True)
    report.write_text("{}\n", encoding="utf-8")

    async def fake_llm(prompt: str) -> str:
        return """
[
  {
    "action": "edit",
    "file": "data/autonomy/audit.jsonl",
    "old_string": "{}",
    "new_string": "changed",
    "reason": "record work"
  }
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)
    engineer._verify = lambda: (_ for _ in ()).throw(AssertionError("self-report edits must not run verification"))

    result = asyncio.run(engineer.execute(CodeTask("fix the project", max_iterations=1)))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert report.read_text(encoding="utf-8") == "{}\n"
    assert result["iterations"][0]["verification"]["stage"] == "skipped_no_changes"
    assert "no edit/write file changes" in result["error"]
    assert "self-report artifacts" in result["iterations"][0]["execution"][0]["error"]


def test_code_engineer_rejects_placeholder_edits(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")

    async def fake_llm(prompt: str) -> str:
        return """
[
  {
    "action": "edit",
    "file": "app.py",
    "old_string": "VALUE = 1",
    "new_string": "PLACEHOLDER_AFTER_READ",
    "reason": "bad placeholder"
  }
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)
    engineer._verify = lambda: (_ for _ in ()).throw(AssertionError("placeholder edits must not run verification"))

    result = asyncio.run(engineer.execute(CodeTask("fix app", target_files=["app.py"], max_iterations=1)))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert source.read_text(encoding="utf-8") == "VALUE = 1\n"
    assert "placeholder edits" in result["iterations"][0]["execution"][0]["error"]


def test_code_engineer_reports_real_changed_files_for_assessment(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")

    async def fake_llm(prompt: str) -> str:
        return """
[
  {
    "action": "edit",
    "file": "app.py",
    "old_string": "VALUE = 1",
    "new_string": "VALUE = 2",
    "reason": "update value"
  }
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)
    engineer._verify = lambda: {"ok": True, "stage": "tests"}

    result = asyncio.run(engineer.execute(CodeTask("change VALUE", target_files=["app.py"])))
    assessment = assess_task_result(
        infer_task_contract("帮我修改项目代码"),
        [{"tool": "code_engineer", "args": {"task": "change VALUE"}, "result": result}],
        "已修改",
    )

    assert result["ok"] is True
    assert result["files_changed"] == ["app.py"]
    assert source.read_text(encoding="utf-8") == "VALUE = 2\n"
    assert assessment.status == "completed"
    assert assessment.evidence.artifacts == ["app.py"]
    assert assessment.evidence.verification == ["code_engineer completed"]


def test_code_engineer_rolls_back_failed_verification(tmp_path) -> None:
    source = tmp_path / "app.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")

    async def fake_llm(prompt: str) -> str:
        return """
[
  {
    "action": "edit",
    "file": "app.py",
    "old_string": "VALUE = 1",
    "new_string": "VALUE = 2",
    "reason": "update value"
  }
]
"""

    engineer = CodeEngineer(tmp_path, fake_llm)
    engineer._verify = lambda: {"ok": False, "stage": "tests", "error": "syntax failed"}

    result = asyncio.run(engineer.execute(CodeTask("change VALUE", target_files=["app.py"], max_iterations=1)))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert source.read_text(encoding="utf-8") == "VALUE = 1\n"
    assert result["verification"]["rolled_back_files"] == ["app.py"]
    assert result["iterations"][0]["execution"][-1] == {
        "action": "rollback",
        "ok": True,
        "files": ["app.py"],
    }


def test_code_engineer_assessment_blocks_when_reported_ok_but_verification_failed() -> None:
    assessment = assess_task_result(
        infer_task_contract("帮我修改项目代码"),
        [
            {
                "tool": "code_engineer",
                "args": {"task": "change code"},
                "result": {
                    "ok": True,
                    "files_changed": ["app.py"],
                    "verification": {
                        "ok": False,
                        "checks": [
                            {
                                "name": "backend_tests",
                                "result": {
                                    "ok": False,
                                    "returncode": 1,
                                    "stdout": "",
                                    "stderr": "1 failed",
                                },
                            }
                        ],
                    },
                },
            }
        ],
        "改动已写入，但检查没通过。",
    )

    assert assessment.status == "blocked"
    assert assessment.evidence.files_changed == ["app.py"]
    assert assessment.evidence.verification == []
    assert assessment.evidence.failures == ["代码任务改动后检查没通过"]


def test_code_engineer_verify_runs_project_level_checks(tmp_path) -> None:
    engineer = CodeEngineer(tmp_path, lambda prompt: "[]")
    commands = []

    def fake_run(command, timeout):
        commands.append((command, timeout))
        return {"ok": True, "command": command, "returncode": 0, "stdout": "ok", "stderr": ""}

    engineer._run_project_check_command = fake_run

    result = engineer._verify()

    assert result["ok"] is True
    assert result["stage"] == "project_checks"
    assert commands == [
        ("cd frontend && npm run build", 120),
        (
            "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m pytest backend/tests --disable-warnings",
            180,
        ),
    ]


def test_code_engineer_retry_prompt_includes_nested_verification_error(tmp_path) -> None:
    engineer = CodeEngineer(tmp_path, lambda prompt: "[]")
    prompt = engineer._build_retry_prompt(
        "fix app",
        execution_log=[],
        verification={
            "ok": False,
            "stage": "project_checks",
            "checks": [
                {
                    "name": "project_check",
                    "result": {
                        "ok": False,
                        "command": "cd frontend && npm run build",
                        "returncode": 1,
                        "stdout": "build failed",
                        "stderr": "",
                    },
                }
            ],
        },
    )

    assert "cd frontend && npm run build" in prompt
    assert "build failed" in prompt


def test_code_engineer_reply_does_not_push_processing_record_by_default():
    reply = format_code_engineer_reply({
        "ok": True,
        "files_changed": ["backend/core/prompting.py"],
        "verification": {"ok": True, "checks": [{"command": "pytest -q", "ok": True}]},
    })

    assert reply.startswith("改好了。")
    assert "backend/core/prompting.py" in reply
    assert "检查：" in reply
    assert "处理记录" not in reply


def test_code_engineer_reply_does_not_claim_done_when_verification_failed():
    reply = format_code_engineer_reply({
        "ok": True,
        "files_changed": ["backend/core/prompting.py"],
        "verification": {
            "ok": False,
            "checks": [
                {
                    "name": "backend_tests",
                    "result": {
                        "ok": False,
                        "returncode": 1,
                        "stdout": "",
                        "stderr": "1 failed",
                    },
                }
            ],
        },
    })

    assert reply.startswith("没改成：代码已改动，但检查没通过。")
    assert "改好了" not in reply
    assert "检查结果：backend_tests 未通过" in reply


def test_code_engineer_reply_explains_skipped_verification_for_no_changes():
    reply = format_code_engineer_reply({
        "ok": False,
        "files_changed": [],
        "error": "code_engineer produced no edit/write file changes",
        "verification": {
            "ok": False,
            "stage": "skipped_no_changes",
            "checks": [],
            "error": "code_engineer produced no edit/write file changes",
        },
    })

    assert "没改成：没有产生真实源码改动。" in reply
    assert "检查结果：未运行：没有源码改动可检查" in reply
    assert "skipped_no_changes" not in reply
    assert "no edit/write" not in reply


def test_code_engineer_reply_humanizes_tool_timeout():
    reply = format_code_engineer_reply({
        "ok": False,
        "files_changed": [],
        "error": "tool code_engineer timed out after 30.0s",
    })

    assert "代码修改工具超时" in reply
    assert "拆小后重试" in reply
    assert "code_engineer" not in reply
    assert "timed out" not in reply


def _split_small_prompt() -> str:
    return """把上一次处理拆成一个最小可验证动作，然后只执行第一步。

原目标：修复 backend/core/commander.py 里的工具调用问题
上一轮状态：卡住了
失败点：code_engineer: no changes
已有改动/相关文件：backend/core/commander.py；frontend/src/pages/ChatPage.tsx
已有检查：pytest backend/tests/test_task_contract.py -q
原验收条件：
- 代码修改必须产生真实源码文件变更

要求：
- 不要写长报告。
- 只选一个最小动作执行。
- 必须实际执行，并在结果里简短说明查了什么、改了什么或跑了什么。
- 如果还是不能执行，直接说阻塞点。"""


def test_split_small_task_reply_is_compacted_with_recovery_wording():
    dispatcher = CodeEngineerDispatcherStub(files_changed=["backend/core/commander.py"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-split-small-code-engineer"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(_split_small_prompt(), include_debug=True))

    assert result["plan"]["intent"] == "split_small_task"
    assert [name for name, _args in dispatcher.calls] == ["code_engineer"]
    assert dispatcher.calls[0][1]["target_files"] == [
        "backend/core/commander.py",
        "frontend/src/pages/ChatPage.tsx",
    ]
    assert dispatcher.calls[0][1]["max_iterations"] == 1
    assert "只做一个最小源码改动" in dispatcher.calls[0][1]["task"]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["files_changed"] == ["backend/core/commander.py"]
    assert result["task_assessment"]["evidence"]["verification"] == ["code_engineer completed"]
    assert "已拆小执行：修复 backend/core/commander.py 里的工具调用问题" in result["text"]
    assert "处理文件：backend/core/commander.py" in result["text"]
    assert "检查：code_engineer completed" in result["text"]


def test_code_engineer_task_runs_once_and_reports_changed_files():
    dispatcher = CodeEngineerDispatcherStub(files_changed=["frontend/src/pages/ChatPage.tsx"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-code-engineer-task"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我修改 frontend/src/pages/ChatPage.tsx，修复按钮文案", include_debug=True))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["code_engineer"]
    assert dispatcher.calls[0][1]["target_files"] == ["frontend/src/pages/ChatPage.tsx"]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["artifacts"] == ["frontend/src/pages/ChatPage.tsx"]
    assert result["task_assessment"]["evidence"]["verification"] == ["code_engineer completed"]
    assert "改好了。" in result["text"]
    assert "frontend/src/pages/ChatPage.tsx" in result["text"]


def test_static_intent_cleanup_uses_code_engineer_not_boundary_check():
    dispatcher = CodeEngineerDispatcherStub(files_changed=["backend/core/task_interpreter.py"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-static-intent-cleanup-code-engineer"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("所以进行静态意图清理工作", include_debug=True))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["plan"]["tool"] == "code_engineer"
    assert result["plan"]["args"]["task"] == "所以进行静态意图清理工作"
    assert result["plan"]["args"]["target_files"] == []
    assert result["task_contract"]["kind"] == "code_work"
    assert "代码修改必须产生真实源码文件变更" in result["task_contract"]["acceptance_checks"]
    assert [name for name, _args in dispatcher.calls] == ["code_engineer"]
    assert dispatcher.calls[0][1]["task"] == "所以进行静态意图清理工作"
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_run"]["status"] == "completed"
    assert "改好了。" in result["text"]
    assert "backend/core/task_interpreter.py" in result["text"]


def test_reply_surface_repair_uses_reply_source_scope():
    dispatcher = CodeEngineerDispatcherStub(files_changed=["backend/core/chat_turn.py"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-reply-surface-repair"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "把冷小北朝着工作搭子的方向更改，回复不要那么弱智",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["task_contract"]["kind"] == "code_work"
    assert [name for name, _args in dispatcher.calls] == ["code_engineer"]
    assert dispatcher.calls[0][1]["target_files"] == [
        "backend/core/chat_turn.py",
        "backend/tests/test_chat_turn.py",
        "backend/core/task_interpreter.py",
        "backend/tests/test_task_planner.py",
    ]
    assert dispatcher.calls[0][1]["max_iterations"] == 1
    assert "不要新增 response_formatting sanitizer" in dispatcher.calls[0][1]["task"]
    assert "用户明确要求改冷小北的回复/聊天表现" in dispatcher.calls[0][1]["task"]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["files_changed"] == ["backend/core/chat_turn.py"]


def test_work_partner_expectation_feedback_without_action_does_not_use_code_engineer():
    dispatcher = CodeEngineerDispatcherStub(files_changed=["backend/core/task_interpreter.py"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-work-partner-expectation-code-engineer"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message(
        "我需要的是一个可以帮我解决问题的工作达子，不是一个回复都回复不好的聊天只能力",
        include_debug=True,
    ))

    assert result["plan"]["intent"] == "chat"
    assert result.get("task_contract") is None
    assert dispatcher.calls == []


def test_code_engineer_task_blocks_when_no_real_code_change():
    dispatcher = CodeEngineerDispatcherStub(ok=False, files_changed=[])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-code-engineer-no-change"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("修复 backend/core/commander.py 里的工具调用问题", include_debug=True))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_assessment"]["evidence"]["artifacts"] == []
    assert result["task_assessment"]["evidence"]["failures"]
    assert "没改成" in result["text"]
    assert "没有产生真实源码改动" in result["text"]
    assert "code_engineer produced" not in result["text"]
    assert "no edit/write" not in result["text"]


def test_code_engineer_task_blocks_when_verification_fails_after_changes():
    class VerificationFailedDispatcher(CodeEngineerDispatcherStub):
        async def dispatch(self, name, args):
            self.calls.append((name, args))
            assert name == "code_engineer"
            return {
                "ok": True,
                "tool": name,
                "result": {
                    "ok": True,
                    "files_changed": ["backend/core/commander.py"],
                    "verification": {
                        "ok": False,
                        "checks": [
                            {
                                "name": "backend_tests",
                                "result": {
                                    "ok": False,
                                    "returncode": 1,
                                    "stdout": "",
                                    "stderr": "1 failed",
                                },
                            }
                        ],
                    },
                },
            }

    dispatcher = VerificationFailedDispatcher()
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-code-engineer-verification-failed"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("修复 backend/core/commander.py 里的工具调用问题", include_debug=True))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_assessment"]["evidence"]["files_changed"] == ["backend/core/commander.py"]
    assert result["task_assessment"]["evidence"]["verification"] == []
    assert result["task_assessment"]["evidence"]["failures"] == ["代码任务改动后检查没通过"]
    assert result["task_run"]["status"] == "blocked"
    assert result["task_run"]["verification"]["status"] == "failed"
    assert "没改成：代码已改动，但检查没通过。" in result["text"]
    assert "改好了" not in result["text"]
