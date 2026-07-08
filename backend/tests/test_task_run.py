"""Tests for the product-facing TaskRun boundary."""

from __future__ import annotations

from backend.core.task_run import (
    TaskArtifact,
    TaskFailure,
    TaskPresentation,
    TaskRun,
    TaskVerification,
    task_presentation,
    task_run_from_assessment,
)


def test_public_dict_hides_internal_debug_fields():
    run = TaskRun(
        id="run-1",
        session_id="session-1",
        objective="做一个桌面小工具",
        kind="local_artifact",
        status="completed",
        user_result="小工具做好了，放在桌面。",
        internal={
            "trace_id": "trace-1",
            "raw_tool_payload": {"secret_debug": True},
            "developer_task_id": "task-1",
        },
    )

    data = run.to_public_dict()

    assert data["id"] == "run-1"
    assert data["objective"] == "做一个桌面小工具"
    assert data["user_result"] == "小工具做好了，放在桌面。"
    assert "internal" not in data
    assert "trace_id" not in str(data)
    assert "developer_task_id" not in str(data)


def test_public_dict_projects_actions_to_user_fields_only():
    run = TaskRun(
        id="run-actions-1",
        objective="打开浏览器搜索资料",
        kind="browser_work",
        status="completed",
        actions=[
            {},
            "",
            {
                "label": "完成 1 次浏览器操作",
                "status": "done",
                "tool_call": {"name": "browser_open", "args": {"url": "https://example.com"}},
                "raw_tool_payload": {"debug": True},
                "elapsed_ms": 42,
            }
        ],
        next_actions=[
            {},
            {
                "id": "open",
                "label": "打开",
                "path": "/tmp/result.html",
                "trace_id": "trace-1",
                "raw_args": "{}",
            }
        ],
        internal={"trace_id": "trace-1"},
    )

    data = run.to_public_dict()

    assert data["actions"] == [{"label": "完成 1 次浏览器操作", "status": "done"}]
    assert data["next_actions"] == [{"id": "open", "label": "打开", "path": "/tmp/result.html"}]
    assert "tool_call" not in str(data)
    assert "raw_tool_payload" not in str(data)
    assert "elapsed_ms" not in str(data)
    assert "trace_id" not in str(data)


def test_debug_dict_includes_internal_fields_for_developer_surfaces():
    run = TaskRun(
        id="run-1",
        objective="跑项目检查",
        kind="local_check",
        internal={"trace_id": "trace-1"},
    )

    data = run.to_debug_dict()

    assert data["internal"] == {"trace_id": "trace-1"}


def test_public_dict_includes_frontend_ready_presentation_without_debug_terms():
    run = TaskRun(
        id="run-1",
        objective="跑项目检查",
        kind="code_work",
        status="completed",
        evidence={
            "commands_run": ["PYTHONDONTWRITEBYTECODE=1 pytest backend/tests -q"],
            "verification": ["650 passed"],
        },
        verification=TaskVerification(
            status="passed",
            summary="已完成 1 项检查。",
            checks=["650 passed"],
        ),
        user_result="检查通过。",
        internal={"trace_id": "trace-1", "developer_task_id": "task-1", "tool_call": {"raw": True}},
    )

    data = run.to_public_dict()

    assert data["presentation"]["tone"] == "ok"
    assert data["presentation"]["headline"] == "代码任务已处理"
    assert data["presentation"]["status_label"] == "已完成并检查"
    assert data["presentation"]["next_step"] == ""
    assert "运行 1 项本地检查" in data["presentation"]["evidence_summary"]
    assert "trace_id" not in str(data["presentation"])
    assert "developer_task_id" not in str(data["presentation"])
    assert "tool_call" not in str(data["presentation"])


def test_public_dict_humanizes_evidence_before_frontend_contract():
    run = TaskRun(
        id="run-public-evidence",
        objective="修复执行失败",
        kind="code_work",
        status="blocked",
        evidence={
            "tools_used": ["code_engineer"],
            "verification": ["code_engineer completed"],
            "failures": ["tool code_engineer timed out after 30.0s"],
        },
        verification=TaskVerification(
            status="failed",
            summary="verification failed",
            checks=["code_engineer completed"],
        ),
        failure=TaskFailure(
            layer="execution",
            category="failed",
            summary="tool code_engineer timed out after 30.0s",
            next_step="重试前缩小范围。",
            evidence=["shell_exec: failed"],
        ),
    )

    data = run.to_public_dict()
    public_text = str(data)

    assert "tools_used" not in data["evidence"]
    assert data["evidence"]["verification"] == ["代码检查已完成"]
    assert data["evidence"]["failures"] == ["代码任务没有跑通"]
    assert data["verification"]["summary"] == "自动检查没有通过，还不能确认任务完成"
    assert data["verification"]["checks"] == ["代码检查已完成"]
    assert data["failure"]["summary"] == "代码任务没有跑通"
    assert data["failure"]["evidence"] == ["本地命令没有执行成功"]
    assert "code_engineer" not in public_text
    assert "shell_exec" not in public_text
    assert "tool_call" not in public_text


def test_project_check_presentation_is_verification_not_code_task():
    run = task_run_from_assessment(
        run_id="turn-check-1",
        session_id="session-1",
        objective="实际去使用下，跑起来验证",
        kind="code_work",
        plan_steps=["运行匹配的项目检查或测试", "回复中给出通过/失败摘要"],
        assessment={
            "status": "completed",
            "productive": True,
            "reason": "completed",
            "evidence": {
                "tools_used": ["shell_exec"],
                "files_read": [],
                "files_changed": [],
                "commands_run": ["cd frontend && npm run build"],
                "web_queries": [],
                "browser_actions": [],
                "artifacts": [],
                "verification": ["cd frontend && npm run build"],
                "failures": [],
            },
        },
        user_result="项目检查完成。",
        plan_intent="project_check",
    ).to_public_dict()

    assert run["kind"] == "local_work"
    assert run["presentation"]["headline"] == "项目验证已完成"
    assert "代码任务" not in str(run["presentation"])


def test_browser_action_maps_to_browser_work_task_run():
    run = task_run_from_assessment(
        run_id="turn-browser-1",
        session_id="session-1",
        objective="打开浏览器搜索 Otoman 的视频",
        kind="local_work",
        plan_steps=["如果用户要求打开浏览器，必须产生真实浏览器动作"],
        assessment={
            "status": "completed",
            "productive": True,
            "reason": "work completed",
            "evidence": {
                "tools_used": ["browser_search"],
                "files_read": [],
                "files_changed": [],
                "commands_run": [],
                "web_queries": ["https://www.google.com/search?q=Otoman 的视频"],
                "browser_actions": ["Otoman 的视频"],
                "artifacts": [],
                "verification": [],
                "failures": [],
            },
        },
        user_result="浏览器搜索已执行。",
        plan_intent="browser_action",
    ).to_public_dict()

    assert run["kind"] == "browser_work"
    assert run["presentation"]["headline"] == "浏览器动作已完成"
    assert "完成 1 次浏览器操作" in run["presentation"]["evidence_summary"]
    assert run["presentation"]["source_summary"] == ["https://www.google.com/search?q=Otoman 的视频"]
    assert run["presentation"]["activity_summary"] == ["Otoman 的视频"]


def test_direct_local_work_uses_specific_task_run_headlines():
    command_run = task_run_from_assessment(
        run_id="turn-shell-1",
        session_id="session-1",
        objective="运行 python3 --version",
        kind="local_work",
        plan_steps=["运行明确本地命令"],
        assessment={
            "status": "completed",
            "productive": True,
            "reason": "work completed",
            "evidence": {
                "tools_used": ["shell_readonly"],
                "files_read": [],
                "files_changed": [],
                "commands_run": ["python3 --version"],
                "web_queries": [],
                "browser_actions": [],
                "artifacts": [],
                "verification": [],
                "failures": [],
            },
        },
        user_result="跑完了。",
        plan_intent="direct_shell",
    ).to_public_dict()

    file_run = task_run_from_assessment(
        run_id="turn-file-1",
        session_id="session-1",
        objective="看下 backend/core/commander.py",
        kind="local_work",
        plan_steps=["读取明确路径或文件名，并把内容/摘要直接返回给用户"],
        assessment={
            "status": "completed",
            "productive": True,
            "reason": "work completed",
            "evidence": {
                "tools_used": ["filesystem_read"],
                "files_read": ["backend/core/commander.py"],
                "files_changed": [],
                "commands_run": [],
                "web_queries": [],
                "browser_actions": [],
                "artifacts": [],
                "verification": [],
                "failures": [],
            },
        },
        user_result="读完了。",
        plan_intent="local_file_read",
    ).to_public_dict()

    assert command_run["presentation"]["headline"] == "命令已执行"
    assert file_run["presentation"]["headline"] == "文件已读取"


def test_task_run_serializes_artifacts_verification_failure_and_next_actions():
    run = TaskRun(
        id="run-2",
        objective="生成可打开的 HTML",
        kind="local_artifact",
        status="completed_unverified",
        plan=["写入 HTML 文件", "检查文件非空"],
        actions=[{"label": "写文件", "status": "done"}],
        evidence={
            "files_changed": ["/Users/panhao/Desktop/demo/index.html"],
            "commands_run": ["test -s /Users/panhao/Desktop/demo/index.html"],
        },
        artifacts=[
            TaskArtifact(
                path="/Users/panhao/Desktop/demo/index.html",
                kind="html",
                label="本地页面",
                actions=["open", "preview"],
            )
        ],
        verification=TaskVerification(
            status="warning",
            summary="文件存在，但还没有浏览器预览截图。",
            checks=["test -s passed"],
        ),
        failure=TaskFailure(
            layer="verification",
            category="preview_missing",
            summary="浏览器预览未执行。",
            next_step="补一次页面预览检查。",
            evidence=["no browser_screenshot observation"],
        ),
        next_actions=[
            {"id": "preview", "label": "预览页面"},
            {"id": "open", "label": "打开文件"},
        ],
        user_result="页面已生成，但还需要补预览检查。",
    )

    data = run.to_public_dict()

    assert data["plan"] == ["写入 HTML 文件", "检查文件非空"]
    assert data["actions"] == [{"label": "写文件", "status": "done"}]
    assert data["evidence"]["files_changed"] == ["/Users/panhao/Desktop/demo/index.html"]
    assert data["artifacts"][0]["kind"] == "html"
    assert data["artifacts"][0]["actions"] == ["open", "preview"]
    assert data["verification"]["summary"] == "文件存在，但还没有浏览器预览截图。"
    assert data["failure"]["layer"] == "verification"
    assert data["failure"]["next_step"] == "补一次页面预览检查。"
    assert data["next_actions"][0]["label"] == "预览页面"
    assert data["presentation"]["headline"] == "本地页面已生成，待确认"
    assert data["presentation"]["primary_action"]["id"] == "verify"
    assert data["presentation"]["primary_action"]["prompt"].startswith("补一次检查")
    assert data["presentation"]["next_step"] == "补一次页面预览检查。"


def test_public_task_run_contract_preserves_complete_execution_loop():
    assessment = {
        "status": "completed_unverified",
        "productive": True,
        "reason": "work progressed but no verification command/result was observed",
        "evidence": {
            "tools_used": ["filesystem_write"],
            "files_read": ["docs/source.md"],
            "files_changed": ["/Users/panhao/Desktop/lengxiaobei-artifacts/report.md"],
            "commands_run": ["test -s /Users/panhao/Desktop/lengxiaobei-artifacts/report.md"],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": ["/Users/panhao/Desktop/lengxiaobei-artifacts/report.md"],
            "verification": [],
            "failures": [],
        },
    }

    data = task_run_from_assessment(
        run_id="turn-loop-1",
        session_id="session-1",
        objective="把桌面资料整理成报告",
        kind="local_work",
        plan_steps=["读取资料", "生成报告文件", "检查报告可用"],
        assessment=assessment,
        user_result="报告已生成，还需要补一次确认。",
        plan_intent="local_markdown_artifact",
        plan_args={"path": "/Users/panhao/Desktop/lengxiaobei-artifacts/report.md"},
        internal={"trace_id": "trace-1", "tool_call": {"name": "filesystem_write"}},
    ).to_public_dict()

    assert set(data) >= {
        "id",
        "session_id",
        "objective",
        "kind",
        "status",
        "plan",
        "actions",
        "evidence",
        "artifacts",
        "verification",
        "failure",
        "next_actions",
        "user_result",
        "presentation",
    }
    assert data["objective"] == "把桌面资料整理成报告"
    assert data["plan"] == ["读取资料", "生成报告文件", "检查报告可用"]
    assert data["actions"]
    assert data["evidence"]["files_read"] == ["docs/source.md"]
    assert data["artifacts"][0]["path"].endswith("/report.md")
    assert data["verification"]["status"] == "missing"
    assert data["failure"]["layer"] == "verification"
    assert {action["id"] for action in data["next_actions"]} >= {"open", "verify", "split_small"}
    assert set(data["presentation"]) >= {
        "tone",
        "headline",
        "detail",
        "status_label",
        "progress_label",
        "evidence_summary",
        "artifact_summary",
        "source_summary",
        "activity_summary",
        "primary_action",
        "next_step",
        "delivery_tone",
    }
    assert data["presentation"]["primary_action"]["id"] == "verify"
    assert data["presentation"]["next_step"] == "补一次读回或检查，确认产物真的可用。"
    public_text = str(data)
    assert "trace_id" not in public_text
    assert "tool_call" not in public_text
    assert "filesystem_write" not in public_text


def test_task_presentation_for_blocked_task_prefers_failure_next_step():
    run = TaskRun(
        id="run-3",
        objective="打开浏览器搜索视频",
        kind="research",
        status="blocked",
        failure=TaskFailure(
            layer="tool",
            category="browser_unavailable",
            summary="浏览器工具不可用。",
            next_step="确认浏览器连接后重试。",
        ),
    )

    presentation = task_presentation(run)

    assert isinstance(presentation, TaskPresentation)
    assert presentation.tone == "error"
    assert presentation.headline == "搜索没跑通"
    assert presentation.detail == "浏览器工具不可用。"
    assert presentation.progress_label == "需要下一步"
    assert presentation.next_step == "确认浏览器连接后重试。"


def test_task_run_for_failed_code_verification_hides_internal_tool_names():
    assessment = {
        "status": "blocked",
        "productive": True,
        "reason": "检查没通过，不能确认任务已经完成",
        "evidence": {
            "tools_used": ["code_engineer"],
            "files_read": [],
            "files_changed": ["backend/core/commander.py"],
            "commands_run": [],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": ["backend/core/commander.py"],
            "verification": [],
            "failures": ["代码任务改动后检查没通过"],
        },
    }

    data = task_run_from_assessment(
        run_id="turn-code-fail",
        session_id="session-1",
        objective="修复 commander 工具调用问题",
        kind="code_work",
        plan_steps=["修改源码", "运行检查"],
        assessment=assessment,
        user_result="没改成：检查没过。",
        plan_intent="code_engineer_task",
    ).to_public_dict()

    assert data["status"] == "blocked"
    assert data["verification"]["status"] == "failed"
    assert data["failure"]["summary"] == "代码任务改动后检查没通过"
    assert data["presentation"]["headline"] == "代码任务没跑通"
    assert data["presentation"]["detail"] == "代码任务改动后检查没通过"
    assert data["presentation"]["primary_action"]["id"] == "verify"
    public_text = str(data["presentation"])
    assert "code_engineer" not in public_text
    assert "verification failed" not in public_text


def test_task_run_for_code_engineer_timeout_hides_internal_tool_error():
    assessment = {
        "status": "blocked",
        "productive": False,
        "reason": "all observed tool activity failed or produced no usable progress",
        "evidence": {
            "tools_used": ["code_engineer"],
            "files_read": [],
            "files_changed": [],
            "commands_run": [],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": [],
            "verification": [],
            "failures": ["代码修改工具超时，任务没有真正改成"],
        },
    }

    data = task_run_from_assessment(
        run_id="turn-code-timeout",
        session_id="session-1",
        objective="清理静态意图路由",
        kind="code_work",
        plan_steps=["直接回答用户问题"],
        assessment=assessment,
        user_result="没改成：代码修改工具超时，任务没有真正改成。",
        plan_intent="code_engineer_task",
    ).to_public_dict()

    assert data["failure"]["summary"] == "代码修改工具超时，任务没有真正改成"
    assert data["presentation"]["detail"] == "代码修改工具超时，任务没有真正改成"
    public_text = str({
        "failure": data["failure"],
        "presentation": data["presentation"],
    })
    assert "code_engineer" not in public_text
    assert "timed out" not in public_text


def test_task_run_for_unverified_artifact_includes_failure_next_step():
    assessment = {
        "status": "completed_unverified",
        "productive": True,
        "reason": "work progressed but no verification command/result was observed",
        "evidence": {
            "tools_used": ["filesystem_write"],
            "files_read": [],
            "files_changed": ["/tmp/lengxiaobei-note.txt"],
            "commands_run": [],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": ["/tmp/lengxiaobei-note.txt"],
            "verification": [],
            "failures": [],
        },
    }

    data = task_run_from_assessment(
        run_id="turn-unverified-file",
        session_id="session-1",
        objective="把这个保存成文件",
        kind="local_work",
        plan_steps=["产物必须落到真实路径", "必须读回或检查产物可用"],
        assessment=assessment,
        user_result="保存好了",
        plan_intent="general_task",
    ).to_public_dict()

    assert data["status"] == "completed_unverified"
    assert data["verification"]["status"] == "missing"
    assert data["failure"]["layer"] == "verification"
    assert data["failure"]["category"] == "completed_unverified"
    assert "还没有完成可确认的检查" in data["failure"]["summary"]
    assert data["failure"]["next_step"] == "补一次读回或检查，确认产物真的可用。"
    assert data["presentation"]["primary_action"]["id"] == "verify"
    assert data["presentation"]["next_step"] == "补一次读回或检查，确认产物真的可用。"


def test_answered_chat_run_stays_plain_for_frontend():
    assessment = {
        "status": "answered",
        "productive": True,
        "reason": "direct answer completed",
        "evidence": {
            "tools_used": [],
            "files_read": [],
            "files_changed": [],
            "commands_run": [],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": [],
            "verification": [],
            "failures": [],
        },
    }

    run = task_run_from_assessment(
        run_id="turn-chat-1",
        session_id="session-1",
        objective="普通聊天",
        kind="chat",
        plan_steps=["直接回答用户问题"],
        assessment=assessment,
        user_result="我知道，这个回复确实很别扭。",
        plan_intent="chat",
    )

    data = run.to_public_dict()

    assert data["kind"] == "chat"
    assert data["status"] == "answered"
    assert data["actions"] == []
    assert data["verification"] is None
    assert data["failure"] is None
    assert data["next_actions"] == []
    assert data["presentation"]["headline"] == "已回答"
    assert data["presentation"]["detail"] == "我知道，这个回复确实很别扭。"
    assert data["presentation"]["primary_action"] is None
    assert "no external action" not in str(data)


def test_completed_tool_run_presentation_hides_internal_assessment_reason():
    assessment = {
        "status": "completed",
        "productive": True,
        "reason": "work completed",
        "evidence": {
            "tools_used": ["filesystem_read"],
            "files_read": ["backend/core/commander.py"],
            "files_changed": [],
            "commands_run": [],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": [],
            "verification": [],
            "failures": [],
        },
    }

    run = task_run_from_assessment(
        run_id="turn-read-1",
        session_id="session-1",
        objective="看下 backend/core/commander.py",
        kind="local_work",
        plan_steps=["读取明确路径或文件名，并把内容/摘要直接返回给用户"],
        assessment=assessment,
        user_result="读完了，commander.py 是主调度入口。",
        plan_intent="local_file_read",
    )

    data = run.to_public_dict()

    assert data["verification"]["status"] == "not_required"
    assert data["verification"]["summary"] == "这轮不需要额外检查。"
    assert data["next_actions"] == []
    assert data["presentation"]["primary_action"] is None
    assert data["presentation"]["detail"] == "读完了，commander.py 是主调度入口。"
    assert "work completed" not in str(data["presentation"])
    assert "tool-backed work completed" not in str(data["presentation"])


def test_task_run_projects_memory_search_evidence_for_frontend():
    assessment = {
        "status": "completed",
        "productive": True,
        "reason": "memory search completed",
        "evidence": {
            "tools_used": ["memory_search"],
            "files_read": [],
            "files_changed": [],
            "commands_run": [],
            "web_queries": [],
            "memory_queries": ["八项原则"],
            "memory_results": ["八项原则：架构先行、源头修复、砍掉半成品。"],
            "browser_actions": [],
            "artifacts": [],
            "verification": [],
            "failures": [],
        },
    }

    run = task_run_from_assessment(
        run_id="turn-memory-1",
        session_id="session-1",
        objective="查一下聊天记录里我说过的八项原则",
        kind="local_work",
        plan_steps=["必须基于真实 memory_search 结果回答"],
        assessment=assessment,
        user_result="找到了八项原则。",
        plan_intent="general_task",
    )

    data = run.to_public_dict()

    assert data["evidence"]["memory_queries"] == ["八项原则"]
    assert data["evidence"]["memory_results"] == [
        "八项原则：架构先行、源头修复、砍掉半成品。"
    ]
    assert {"label": "完成 1 次记忆检索", "status": "done"} in data["actions"]
    assert "检索记忆 1 次" in data["presentation"]["evidence_summary"]


def test_task_run_from_assessment_maps_local_artifact_for_frontend():
    assessment = {
        "status": "completed",
        "productive": True,
        "reason": "work completed",
        "evidence": {
            "tools_used": ["filesystem_write", "shell_readonly", "browser_screenshot"],
            "files_read": [],
            "files_changed": [
                "/Users/panhao/Desktop/lengxiaobei-artifacts/番茄钟/index.html",
                "/Users/panhao/Desktop/lengxiaobei-artifacts/番茄钟/preview.png",
            ],
            "commands_run": [
                "python3 - <<'PY'\nprint('ok')\nPY",
            ],
            "web_queries": [],
            "browser_actions": [
                "file:///Users/panhao/Desktop/lengxiaobei-artifacts/番茄钟/index.html",
            ],
            "artifacts": [
                "/Users/panhao/Desktop/lengxiaobei-artifacts/番茄钟/index.html",
                "/Users/panhao/Desktop/lengxiaobei-artifacts/番茄钟/preview.png",
            ],
            "verification": [
                "python3 - <<'PY'\nprint('ok')\nPY",
                "browser_screenshot:file:///Users/panhao/Desktop/lengxiaobei-artifacts/番茄钟/index.html",
            ],
            "failures": [],
        },
    }

    run = task_run_from_assessment(
        run_id="turn-1",
        session_id="session-1",
        objective="帮我做一个番茄钟网页工具，保存到桌面",
        kind="local_work",
        plan_steps=["产物必须落到真实路径", "回复中用用户能懂的话说明产物放在哪里"],
        assessment=assessment,
        user_result="「番茄钟」做好了，放在桌面。",
        plan_intent="local_html_artifact",
        plan_args={"title": "番茄钟", "kind": "pomodoro"},
        internal={"raw_tool_payload": {"debug": True}},
    )

    data = run.to_public_dict()

    assert data["kind"] == "local_artifact"
    assert data["status"] == "completed"
    assert data["artifacts"][0]["kind"] == "html"
    assert data["artifacts"][0]["label"] == "本地页面"
    assert data["artifacts"][0]["preview_path"].endswith("/preview.png")
    assert data["verification"]["status"] == "passed"
    assert data["next_actions"][0]["id"] == "open"
    assert data["next_actions"][0]["prompt"].startswith("继续处理上一次任务：帮我做一个番茄钟网页工具")
    assert {action["id"] for action in data["next_actions"]} >= {"open", "preview", "install", "remove"}
    assert "raw_tool_payload" not in str(data)


def test_task_run_keeps_local_artifact_followup_targets_public():
    assessment = {
        "status": "completed",
        "productive": True,
        "reason": "completed",
        "evidence": {
            "tools_used": ["shell_exec"],
            "files_read": [],
            "files_changed": [],
            "commands_run": ["open /tmp/lxb/snake/index.html"],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": [],
            "verification": ["open /tmp/lxb/snake/index.html"],
            "failures": [],
        },
    }

    opened = task_run_from_assessment(
        run_id="turn-open-1",
        session_id="session-1",
        objective="打开刚才那个",
        kind="local_work",
        plan_steps=["打开本地产物"],
        assessment=assessment,
        user_result="已打开。",
        plan_intent="open_recent_artifact",
        plan_args={
            "path": "/tmp/lxb/snake/index.html",
            "target_path": "/tmp/lxb/snake/index.html",
            "launcher_path": "/tmp/lxb/贪吃蛇小游戏 启动.command",
        },
    ).to_public_dict()

    installed = task_run_from_assessment(
        run_id="turn-install-1",
        session_id="session-1",
        objective="装到桌面",
        kind="local_work",
        plan_steps=["生成桌面入口"],
        assessment={**assessment, "evidence": {**assessment["evidence"], "artifacts": []}},
        user_result="桌面入口装好了。",
        plan_intent="install_recent_artifact",
        plan_args={
            "path": "/tmp/lxb/snake/index.html",
            "launcher_path": "/tmp/lxb/贪吃蛇小游戏 启动.command",
        },
    ).to_public_dict()

    removed = task_run_from_assessment(
        run_id="turn-remove-1",
        session_id="session-1",
        objective="删掉刚才那个工具",
        kind="local_work",
        plan_steps=["删除本地产物"],
        assessment=assessment,
        user_result="删好了。",
        plan_intent="remove_recent_artifact",
        plan_args={
            "path": "/tmp/lxb/snake/index.html",
            "launcher_path": "/tmp/lxb/贪吃蛇小游戏 启动.command",
            "delete_targets": [
                "/tmp/lxb/snake/index.html",
                "/tmp/lxb/贪吃蛇小游戏 启动.command",
            ],
        },
    ).to_public_dict()

    assert opened["presentation"]["delivery_tone"] == "opened"
    assert opened["presentation"]["headline"] == "本地页面已打开"
    assert opened["artifacts"][0]["path"] == "/tmp/lxb/snake/index.html"
    assert {action["id"] for action in opened["next_actions"]} >= {"open", "install", "remove"}
    assert next(action for action in opened["next_actions"] if action["id"] == "open")["prompt"].startswith("继续处理上一次任务：打开刚才那个")

    assert installed["presentation"]["delivery_tone"] == "installed"
    assert installed["presentation"]["headline"] == "桌面入口已安装"
    assert [item["kind"] for item in installed["artifacts"]] == ["html", "launcher"]
    assert any(action["id"] == "open" for action in installed["next_actions"])

    assert removed["presentation"]["delivery_tone"] == "removed"
    assert removed["presentation"]["headline"] == "本地产物已删除"
    assert removed["artifacts"][0]["path"] == "/tmp/lxb/snake/index.html"
    assert removed["next_actions"] == []


def test_task_run_exposes_recovery_actions_as_product_next_actions():
    assessment = {
        "status": "stalled",
        "productive": False,
        "reason": "no real source files were changed",
        "evidence": {
            "tools_used": ["code_engineer"],
            "files_read": [],
            "files_changed": ["backend/core/commander.py"],
            "commands_run": ["python3 scripts/check_python_syntax.py backend/core/commander.py"],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": [],
            "verification": ["syntax check passed"],
            "failures": ["code_engineer: no real source files were changed"],
        },
    }

    data = task_run_from_assessment(
        run_id="turn-recovery-1",
        session_id="session-1",
        objective="修复 backend/core/commander.py 里的工具调用问题",
        kind="code_work",
        plan_steps=["定位问题", "改源码", "跑检查"],
        assessment=assessment,
        user_result="没改成。",
        plan_intent="code_task",
    ).to_public_dict()

    actions = {action["id"]: action for action in data["next_actions"]}

    assert {"verify", "split_small"} <= set(actions)
    assert actions["verify"]["prompt"].startswith("补一次检查，确认上一次处理真的可用。")
    assert "相关文件/产物：backend/core/commander.py" in actions["verify"]["prompt"]
    assert actions["split_small"]["prompt"].startswith("把上一次处理拆成一个最小可验证动作")
    assert "失败点：代码任务没有产生真实源码改动" in actions["split_small"]["prompt"]
    assert "code_engineer" not in actions["split_small"]["prompt"]
    assert data["presentation"]["primary_action"]["id"] == "verify"


def test_task_run_uses_shared_execution_kind_mapping():
    assessment = {
        "status": "completed",
        "productive": True,
        "reason": "completed",
        "evidence": {
            "tools_used": [],
            "files_read": [],
            "files_changed": [],
            "commands_run": [],
            "web_queries": [],
            "browser_actions": [],
            "artifacts": [],
            "verification": [],
            "failures": [],
        },
    }

    run = task_run_from_assessment(
        run_id="turn-kind-1",
        session_id="session-1",
        objective="查一下 AI 新闻",
        kind="local_work",
        plan_steps=["查资料"],
        assessment=assessment,
        user_result="已整理。",
        plan_intent="fast_research",
    )

    assert run.kind == "research"
