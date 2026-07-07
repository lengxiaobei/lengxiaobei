from __future__ import annotations

import asyncio
import logging

from backend.core.agent_types import AgentConfig
from backend.core.code_tasks import format_code_engineer_reply
from backend.core.commander import Commander
from backend.core.task_contract import assess_task_result, infer_task_contract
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


def test_code_engineer_rejects_read_only_plan_even_when_verification_passes(tmp_path) -> None:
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
    engineer._verify = lambda: {"ok": True, "stage": "tests"}

    result = asyncio.run(engineer.execute(CodeTask("fix VALUE", target_files=["app.py"])))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert "no real source files" in result["summary"]
    assert source.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_code_engineer_does_not_count_self_report_artifact_as_change(tmp_path) -> None:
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
    engineer._verify = lambda: {"ok": True, "stage": "tests"}

    result = asyncio.run(engineer.execute(CodeTask("fix the project")))

    assert result["ok"] is False
    assert result["files_changed"] == []
    assert (tmp_path / "data/autonomy/code_snapshot.md").exists()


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


def test_code_engineer_verify_runs_project_level_checks(tmp_path) -> None:
    engineer = CodeEngineer(tmp_path, lambda prompt: "[]")
    commands = []

    def fake_run(command):
        commands.append(command)
        return {"ok": True, "command": " ".join(command), "returncode": 0, "stdout": "ok", "stderr": ""}

    engineer._run_command = fake_run

    result = engineer._verify()

    assert result["ok"] is True
    assert result["stage"] == "project_checks"
    assert commands[0] == ["npm", "run", "check"]
    assert commands[1][1:4] == ["-m", "pytest", "backend/tests"]
    assert "--disable-warnings" in commands[1]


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
                        "command": "npm run check",
                        "returncode": 1,
                        "stdout": "build failed",
                        "stderr": "",
                    },
                }
            ],
        },
    )

    assert "npm run check" in prompt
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


def test_code_engineer_task_runs_once_and_reports_changed_files():
    dispatcher = CodeEngineerDispatcherStub(files_changed=["frontend/src/pages/ChatPage.tsx"])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-code-engineer-task"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("帮我修改 frontend/src/pages/ChatPage.tsx，修复按钮文案"))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["iterations"] == 0
    assert [name for name, _args in dispatcher.calls] == ["code_engineer"]
    assert dispatcher.calls[0][1]["target_files"] == ["frontend/src/pages/ChatPage.tsx"]
    assert result["task_assessment"]["status"] == "completed"
    assert result["task_assessment"]["evidence"]["artifacts"] == ["frontend/src/pages/ChatPage.tsx"]
    assert result["task_assessment"]["evidence"]["verification"] == ["code_engineer completed"]
    assert "改好了。" in result["text"]
    assert "frontend/src/pages/ChatPage.tsx" in result["text"]


def test_code_engineer_task_blocks_when_no_real_code_change():
    dispatcher = CodeEngineerDispatcherStub(ok=False, files_changed=[])
    cmd = Commander(
        dispatcher=dispatcher,
        memory=MemoryStub(),
        logger=logging.getLogger("test-code-engineer-no-change"),
        tools={},
        config=AgentConfig(max_tool_rounds=5),
    )

    result = asyncio.run(cmd.handle_message("修复 backend/core/commander.py 里的工具调用问题"))

    assert result["plan"]["intent"] == "code_engineer_task"
    assert result["iterations"] == 0
    assert result["task_assessment"]["status"] == "blocked"
    assert result["task_assessment"]["evidence"]["artifacts"] == []
    assert result["task_assessment"]["evidence"]["failures"]
    assert "没改成" in result["text"]
    assert "没有产生真实源码改动" in result["text"]
    assert "code_engineer produced" not in result["text"]
    assert "no edit/write" not in result["text"]
