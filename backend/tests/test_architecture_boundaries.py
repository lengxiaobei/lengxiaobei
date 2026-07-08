from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_backend_runtime_source_does_not_name_reference_projects():
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "backend").rglob("*.py")
        if "backend/tests" not in path.as_posix()
    )

    forbidden = [
        "Hermes",
        "OpenClaw",
        "OpenHuman",
        "YourAgent",
        "Ralph",
        "TokenJuice",
        "BrainHooks",
    ]

    for marker in forbidden:
        assert marker not in source


def test_execution_kernel_doc_records_current_public_boundaries():
    source = _read("docs/EXECUTION-KERNEL-REBUILD.md")

    assert "event: step" in source
    assert "event: tool" in source
    assert "Public feedback routes record the event and return only acknowledgement" in source
    assert "`tool_error` and `no_tool_call` stay inside" in source


def test_reply_sanitizer_does_not_regrow_material_analysis_patch():
    source = _read("backend/core/response_formatting.py")

    forbidden = [
        "strip_analysis_material_pushback",
        "_analysis_material_boundary_reply",
        "完整 traceback",
        "相当省事",
        "三选一",
        "现在想从哪",
        "下一步你直接说",
        "手头没有具体场景",
        "具体是哪一类错",
        "是哪种错位",
        "是不是哪种情况",
        "最后一句必须是陈述句",
        "strip_feedback_user_blame",
        "_FEEDBACK_USER_BLAME_RE",
        "_GENERIC_ORG_EXCUSE_RE",
        "strip_pushy_chat_followup",
        "strip_plain_chat_question_tail",
        "strip_defensive_no_task_pushback",
        "strip_offer_question_tail",
        "_PUSHY_CHAT_FOLLOWUP_RE",
        "_PLAIN_CHAT_QUESTION_TAIL_RE",
        "_EMOTIONAL_PROBE_TAIL_RE",
        "_OFFER_QUESTION_TAIL_RE",
        "_DEFENSIVE_NO_TASK_RE",
        "回复最多两段",
        "第二段之后停止",
        "说完就停",
        "不追加使用说明",
        "回答到判断为止",
        "回答到方法为止",
        "不要用条件句或邀请句收尾",
        "输出最多两句",
        "第二句后直接结束",
        "你愿意[^",
        "你(?:先)?告诉我",
        "你直接(?:说|甩|丢|发)",
        "你(?:看|看看)[^",
        "你看看更接近哪种",
        "你想[^",
    ]

    for marker in forbidden:
        assert marker not in source


def test_reply_sanitizer_tests_do_not_pin_phrase_patch_cases():
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "backend/tests").rglob("*.py")
        if path.name != "test_architecture_boundaries.py"
    )

    forbidden = [
        "test_sparse_analysis_reply_stays_on_provided_material",
        "test_bounded_sparse_analysis_does_not_enter_llm_loop",
        "test_provided_context_analysis_closes_without_tools_or_llm",
        "现在想从哪",
        "手头没有具体场景",
        "test_plain_feedback_loop",
        "test_plain_chat_quality_loop",
        "plain_feedback_quality_warned",
        "plain_chat_quality_warned",
        "直接补一个具体判断",
        "把问题交还给用户要材料",
        "普通聊天最终句不用问号",
        "判断点明错位",
        "理由说明为什么让人不舒服",
        "整理上一条回复",
        "再整理一次",
        "输出更完整的正文",
        "polish_history",
        "polished =",
        "可以直接发给用户",
        "普通聊天不要反问收尾",
        "test_compose_chat_turn_polishes",
        "_trim_question_tail",
        "_trim_turn_tail",
        "_looks_like_action_handoff",
        "_split_by_sentence_end",
        "_settle_user_visible_reply",
        "_drop_user_handoff_ending",
        "_is_user_handoff_text",
        "_handoff_fallback",
        "_sentence_chunks",
        "我刚才把这句话处理轻了",
        "_needs_conversation_retry",
        "上一条回复把话又交回了用户",
        "太短太轻",
        "不用问题收尾",
        "不要用追问收尾",
    ]

    for marker in forbidden:
        assert marker not in source


def test_bounded_executor_does_not_host_reply_patch_fallbacks():
    source = _read("backend/core/bounded_execution.py")

    forbidden = [
        "sparse_analysis_reply",
        "bounded-sparse-analysis",
        "Traceback: boom",
        "仅凭这一行能确认失败点",
    ]

    for marker in forbidden:
        assert marker not in source


def test_pasted_context_analysis_stays_out_of_deterministic_routes():
    sources = "\n".join([
        _read("backend/core/direct_turns.py"),
        _read("backend/core/intent_router.py"),
        _read("backend/core/llm_loop_text.py"),
        _read("backend/tests/test_unified_loop.py"),
    ])

    forbidden = [
        "provided_context_analysis",
        "provided-context-analysis",
        "analyze_provided_context(",
        "_pushes_analysis_material_back_to_user",
        "_analysis_material_warning",
        "_analysis_material_final_reply",
        "test_pasted_analysis_retries_when_model_asks_for_more_material",
    ]

    for marker in forbidden:
        assert marker not in sources


def test_static_intent_file_does_not_regrow():
    assert not (ROOT / "backend/core/static_intents.py").exists()


def test_skill_playbooks_do_not_regrow_runtime_registry_tools():
    sources = "\n".join([
        _read("backend/tools/registry.py"),
        _read("backend/core/runtime_tools.py"),
    ])

    forbidden = [
        "skill_list",
        "skill_view",
        "skill_reload",
        "skill_manage",
        "skill_backups",
        "_skill_list",
        "_skill_view",
        "_skill_reload",
        "_skill_manage",
        "_skill_backups",
    ]

    for marker in forbidden:
        assert marker not in sources


def test_skill_library_does_not_regrow_agent_owned_mutation_paths():
    source = _read("backend/skills/loader.py")

    forbidden = [
        "write_skill",
        "delete_skill",
        "restore_skill",
        "list_backups",
        "append_audit",
        "_snapshot_dir",
        "_render_skill_md",
        "_validate_renderable",
        "_backup_dir",
        "agent-owned",
        "mutating op",
    ]

    for marker in forbidden:
        assert marker not in source

    assert not (ROOT / "backend/skills/audit.py").exists()


def test_skill_matching_does_not_write_usage_sidecars():
    commander = _read("backend/core/commander.py")
    loader = _read("backend/skills/loader.py")

    forbidden = [
        "backend.skills import usage",
        "bump_use",
        ".usage.json",
        "usage sidecar",
        "write_text_atomic",
        "append_atomic",
    ]

    for marker in forbidden:
        assert marker not in commander
        assert marker not in loader

    assert not (ROOT / "backend/skills/usage.py").exists()
    assert not (ROOT / "backend/skills/atomic.py").exists()


def test_removed_runtime_residue_paths_do_not_reenter_product_code():
    sources = "\n".join(
        path.read_text(encoding="utf-8")
        for base in ("backend", "frontend/src")
        for path in (ROOT / base).rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".ts", ".tsx"}
        and "backend/tests" not in path.as_posix()
    )

    forbidden = [
        "user_crons.json",
        "burn_pending.json",
        "data/tools",
        "clarifications.json",
        "todos/ux.json",
        ".audit.log",
        "user-cron-",
        "/api/system/burn",
    ]

    for marker in forbidden:
        assert marker not in sources


def test_reply_sanitizer_does_not_own_system_control_intents():
    source = _read("backend/core/response_formatting.py")

    assert "is_gateway_restart_request" not in source
    assert "gateway_restart_reply" not in source


def test_text_loop_does_not_grow_static_feedback_fallbacks():
    source = _read("backend/core/llm_loop_text.py")

    forbidden = [
        "我把工作方式反馈听成了派活",
        "先复现真实输出",
        "agent_expectation_feedback\" in task_contract.capabilities",
        "_should_keep_plain_turn_closed",
        "_hands_plain_turn_back_to_user",
        "_plain_close_warning",
        "不是任务交接",
        "_plain_feedback_reply_needs_reprompt",
        "_plain_feedback_reply_needs_substance",
        "_plain_feedback_reply_hands_back_to_user",
        "_plain_feedback_quality_warning",
        "_plain_feedback_substance_warning",
        "_plain_feedback_handoff_warning",
        "_plain_feedback_quality_warned",
        "_plain_chat_reply_needs_retry",
        "_plain_chat_quality_warning",
        "_plain_chat_quality_warned",
    ]

    for marker in forbidden:
        assert marker not in source


def test_plain_chat_does_not_regrow_static_conversation_contracts():
    sources = "\n".join([
        _read("backend/core/commander.py"),
        _read("backend/core/chat_turn.py"),
        _read("backend/core/task_contract.py"),
        _read("backend/core/prompting.py"),
        _read("backend/core/llm_loop_text.py"),
        _read("backend/core/response_formatting.py"),
    ])

    forbidden = [
        "reply_review",
        "agent_expectation_feedback",
        "reply_packaging_complaint",
        "emotional_frustration",
        "self_design_opinion",
        "_looks_like_reply_review",
        "_looks_like_agent_expectation_feedback",
        "_looks_like_reply_packaging_complaint",
        "_looks_like_emotional_frustration",
        "_looks_like_self_design_opinion",
        "_looks_like_emotion_feedback",
        "_looks_like_reply_quality_feedback",
        "_looks_like_work_partner_expectation_feedback",
        "_looks_like_patch_debt_feedback",
        "_looks_like_evidence_packaging_feedback",
        "_looks_like_design_self_review",
        "_looks_like_product_architecture_judgment",
        "_looks_like_project_state_baseline_feedback",
        "_scenario_turn_guide",
        "_needs_feedback_completion",
        "_is_collaboration_feedback",
        "_completed_feedback_reply",
        "问题在我这边",
        "源头、事实和验证",
        "输出最多两句",
        "第二句后直接结束",
        "不让用户重说当前这句话",
        "不要把当前这句话退回去",
        "选最可能的一种判断",
        "选一个最可能的错位方向",
        "最后一句必须是陈述判断",
        "范围明确的暂定判断",
        "落点要清楚",
        "用陈述句收尾",
        "最终句不用问号",
        "索取补充信息结尾",
        "不要让用户重说",
        "不把问题退回给用户重说",
        "_turns_back_to_user",
        "重新说",
        "再说一遍",
        "test_plain_text_turn_retries_when_model_hands_back_current_message",
        "判断 + 理由",
        "为什么让人不舒服",
        "判断点明错位",
        "理由说明为什么让人不舒服",
        "_plain_chat_context",
        "_repair_direct_chat_reply",
        "_direct_chat_reply_needs_repair",
        "_direct_chat_fallback",
        "_chat_style_context",
        "_revise_chat_reply",
        "_chat_reply_needs_revision",
        "_chat_reply_backup",
        "本轮普通对话回复要求",
        "本次文字回应风格",
        "客服式开场",
        "开放式追问",
        "复述前情",
        "上一条仍在索取上下文",
        "刚才那版仍在要背景",
    ]

    for marker in forbidden:
        assert marker not in sources


def test_chat_turn_does_not_grow_static_tail_phrase_filters():
    source = _read("backend/core/chat_turn.py")

    forbidden = [
        "final_revision_prompt",
        "_edit_final_reply",
        "_build_editor_prompt",
        "_build_declarative_editor_prompt",
        "_build_substance_editor_prompt",
        "_shape_user_facing_reply",
        "_compose_revision_request",
        "_compose_declarative_request",
        "_compose_specific_request",
        "_has_interrogative_mark",
        "_looks_too_small",
        "_remove_final_interrogative_sentence",
        "_contains_question",
        "_drop_trailing_question",
        "_too_thin",
        "_turns_back_to_user",
        "不要让用户重说",
        "不把问题退回给用户重说",
        "重新说",
        "再说一遍",
        "你直接",
        "告诉我",
        "想说就说",
        "最终句不用问号",
    ]

    for marker in forbidden:
        assert marker not in source


def test_direct_chat_turn_tests_do_not_pin_two_llm_passes():
    source = _read("backend/tests/test_unified_loop.py")

    forbidden = [
        'result["iterations"] == 2',
        'len(seen["histories"][1])',
    ]

    for marker in forbidden:
        assert marker not in source


def test_product_frontend_depends_on_task_run_not_raw_task_metadata():
    frontend_sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "frontend/src").rglob("*")
        if path.suffix in {".ts", ".tsx"}
    )

    forbidden = [
        "task_contract",
        "taskContract",
        "task_assessment",
        "taskAssessment",
        "tool_calls",
        "toolCalls",
    ]

    for marker in forbidden:
        assert marker not in frontend_sources


def test_product_frontend_does_not_name_reference_agents():
    frontend_sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "frontend/src").rglob("*")
        if path.suffix in {".ts", ".tsx", ".css"}
    ).lower()

    for marker in ("hermes", "openclaw", "openhuman"):
        assert marker not in frontend_sources


def test_product_frontend_css_does_not_keep_removed_page_shells():
    styles = _read("frontend/src/styles.css")

    removed_shell_selectors = [
        ".agent-card",
        ".agent-module",
        ".agent-overview",
        ".side-panel",
        ".settings-grid",
        ".settings-panel",
        ".metric-grid",
        ".home-status",
        ".status-tile",
        ".monitor-agent-grid",
        ".monitor-full-section",
        ".trend-card",
        ".tool-list",
        ".message-flash",
    ]

    for selector in removed_shell_selectors:
        assert selector not in styles


def test_product_frontend_has_single_stylesheet_entrypoint():
    main = _read("frontend/src/main.tsx")

    assert 'import "./styles.css";' in main
    assert not (ROOT / "frontend/src/styles/globals.css").exists()


def test_product_frontend_does_not_use_internal_trace_naming_for_actions():
    frontend_sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "frontend/src").rglob("*")
        if path.suffix in {".ts", ".tsx", ".css"}
    )

    assert "trace-link" not in frontend_sources
    assert "task-action-link" in frontend_sources


def test_chat_failure_feedback_is_not_rendered_on_every_history_message():
    source = _read("frontend/src/components/Chat/MessageList.tsx")

    assert "const showFailureFeedback = canRegenerate || feedbackState !== null;" in source
    feedback_block = source.split("{showFailureFeedback &&", 1)[1]
    assert 'aria-label="标记没动手"' in feedback_block
    assert 'aria-label="标记答非所问"' in feedback_block


def test_frontend_user_failure_signals_are_recorded_for_learning():
    store = _read("frontend/src/stores/chatStore.ts")
    api = _read("frontend/src/api/failureFeedback.ts")

    assert "function recordFeedbackQuietly" in store
    for source in (
        '"user_cancel"',
        '"regenerate"',
        '"edit_resend"',
        '"stream_error"',
        '"bad_answer"',
        '"didnt_act"',
    ):
        assert source in api
    for signal in (
        'source: "user_cancel"',
        'source: "regenerate"',
        'source: "edit_resend"',
        'source: "stream_error"',
        'userSignal: "cancel_button"',
        'userSignal: "regenerate_button"',
        'userSignal: "edit_and_resend"',
    ):
        assert signal in store
    assert ".catch(() => undefined)" in store


def test_model_switcher_only_lists_verified_usable_models():
    source = _read("frontend/src/components/Chat/ModelSwitcher.tsx")

    assert "if (!cfg.usable) return []" in source
    assert "activeUsable && activeProvider" in source
    assert "usableModels.length === 0" in source
    assert 'title={usableModels.length ? "切换到已实测可用的模型" : "没有已实测可用的模型"}' in source
    assert "cfg.models || []" in source


def test_conversation_route_failure_learning_uses_task_run_not_legacy_assessment():
    source = _read("backend/api/routes/conversations.py")

    assert 'result.get("task_assessment")' not in source
    assert 'result.get("run_id")' not in source
    assert "_turn_mapping(result.get(\"task_run\"))" in source


def test_conversation_failure_events_do_not_trigger_hidden_microtask_discovery():
    source = _read("backend/api/routes/conversations.py")

    assert "_discover_failure_event_tasks" not in source
    assert "task_runner" not in source
    assert "discovered_tasks" not in source


def test_public_failure_feedback_endpoint_does_not_return_internal_event():
    route = _read("backend/api/routes/conversations.py")
    schema = _read("backend/api/schemas.py")
    handler = route.split("async def record_failure_event", 1)[1].split("@router.post(\"/stream\")", 1)[0]
    feedback_source = schema.split("FailureSource = Literal[", 1)[1].split("]", 1)[0]

    assert 'return {"ok": True, "event": event.to_dict()}' not in handler
    assert 'return {"ok": True}' in handler
    assert '"tool_error"' not in feedback_source
    assert '"no_tool_call"' not in feedback_source


def test_local_action_open_response_hides_shell_execution_details():
    source = _read("backend/api/routes/local_actions.py")
    handler = source.split("async def open_local_path", 1)[1].split("@router.get(\"/preview\")", 1)[0]

    assert '"command": command' not in handler
    assert '"result": result' not in handler
    assert "stdout" not in handler
    assert "stderr" not in handler
    assert "shell_exec unavailable" not in handler


def test_failure_event_stalled_class_does_not_point_at_autonomy_runner():
    source = _read("backend/core/failure_event.py")

    assert "autonomy_stalled" not in source
    assert "backend/autonomy/loop.py" not in source
    assert "test_task_runner.py" not in source
    assert "test_task_source.py" not in source
    assert "execution_stalled" in source
    assert "backend/core/task_assessment.py" in source


def test_cli_debug_plan_counts_task_run_actions_not_raw_tool_calls():
    source = _read("backend/cli.py")

    assert 'result.get("tool_calls")' not in source
    assert "_task_run_action_count" in source


def test_product_adapters_request_non_debug_commander_results():
    cli_source = _read("backend/cli.py")
    route_source = _read("backend/api/routes/conversations.py")
    gateway_source = _read("backend/gateway/server.py")
    commander_source = _read("backend/core/commander.py")
    handle_message_signature = commander_source.split("async def handle_message(", 1)[1].split(") -> dict", 1)[0]

    assert "include_debug: bool = False" in handle_message_signature
    assert "include_debug=include_debug" in cli_source
    assert "include_debug=args.show_plan" in cli_source
    assert route_source.count("include_debug=False") == 2
    websocket_call = gateway_source.split("runtime.commander.handle_message(", 1)[1].split(")", 1)[0]
    assert 'channel="websocket"' in websocket_call
    assert "include_debug=False" in websocket_call


def test_public_turn_result_does_not_infer_inline_answers_from_plan():
    source = _read("backend/core/turn_result.py")

    assert 'result.get("plan")' not in source
    assert "_is_inline_answer_result" not in source
    assert 'result.get("inline_answer")' in source
    assert '"iterations":' not in source
    assert '"elapsed_ms":' not in source


def test_frontend_message_state_does_not_store_internal_turn_metrics():
    source = _read("frontend/src/stores/chatStore.ts")

    assert "iterations?: number" not in source
    assert "elapsedMs?: number" not in source
    assert "meta.iterations" not in source
    assert "meta.elapsed_ms" not in source


def test_chat_action_components_do_not_surface_raw_error_messages():
    message_list = _read("frontend/src/components/Chat/MessageList.tsx")
    evidence_chips = _read("frontend/src/components/Chat/EvidenceChips.tsx")
    chat_page = _read("frontend/src/pages/ChatPage.tsx")

    assert "err.message" not in message_list
    assert "String(err)" not in message_list
    assert "err.message" not in evidence_chips
    assert "String(err)" not in evidence_chips
    assert "await res.text()" not in chat_page
    assert "throw new Error(await res.text())" not in chat_page


def test_stream_error_event_does_not_expose_raw_exception_text():
    source = _read("backend/api/routes/conversations.py")

    assert "def _stream_exception_payload" in source
    assert "json.dumps({'error': str(exc)}" not in source
    assert 'json.dumps({"error": str(exc)}' not in source


def test_websocket_turn_failures_use_safe_product_response():
    source = _read("backend/gateway/server.py")

    assert "conversations._record_turn_exception_event" in source
    assert "conversations._turn_exception_reply()" in source
    assert "public_turn_result(result" in source
    assert '"payload": {"message": str(exc)}' not in source
    assert '"payload": {"error": str(exc)}' not in source


def test_task_outcome_panel_uses_structured_failure_not_technical_keyword_buckets():
    source = _read("frontend/src/components/Chat/TaskOutcomePanel.tsx")

    assert 'lower.includes("api")' not in source
    assert 'lower.includes("json")' not in source
    assert 'lower.includes("tool")' not in source
    assert "taskRun.presentation?.detail" in source
    assert "taskRun.presentation?.next_step" in source
    assert "humanOutcomeReason" not in source
    assert "failure?.category" not in source
    assert "failure?.layer" not in source


def test_task_outcome_primary_action_comes_from_task_run_presentation():
    source = _read("frontend/src/components/Chat/TaskOutcomePanel.tsx")

    assert "taskRun.presentation?.primary_action?.id" in source
    assert "shouldShowVerifyAction" not in source
    assert "!primaryActionId &&" not in source


def test_workbench_surfaces_failure_reason_without_internal_failure_labels():
    source = _read("frontend/src/components/Chat/WorkbenchPanel.tsx")
    summary = source.split("function WorkbenchFailureSummary", 1)[1].split("function WorkbenchNextActions", 1)[0]

    assert "function WorkbenchFailureSummary" in source
    assert "taskRun.presentation?.detail" in summary
    assert "taskRun.presentation?.next_step" in summary
    assert "failure.summary" not in summary
    assert "failure.next_step" not in summary
    assert "failure.layer" not in summary
    assert "failure.category" not in summary


def test_workbench_delivery_summary_uses_task_presentation():
    source = _read("frontend/src/components/Chat/WorkbenchPanel.tsx")
    delivery_block = source.split("className={`delivery-status", 1)[1].split("<WorkbenchEvidence", 1)[0]

    assert "workbenchTaskStatusLabel(taskRun)" in source
    assert "taskRun.presentation?.status_label" in source
    assert "workbenchDeliveryTone(taskRun)" in delivery_block
    assert "taskRun.presentation?.tone" in source
    assert "workbenchDeliveryHeadline(taskRun)" in delivery_block
    assert "workbenchDeliveryDetail(taskRun)" in delivery_block
    assert "taskRun.user_result" not in delivery_block
    assert "taskRun.verification?.summary" not in delivery_block
    assert "taskRun.presentation?.detail" in source


def test_task_delivery_card_uses_task_presentation_for_summary():
    source = _read("frontend/src/components/Chat/TaskDeliveryCard.tsx")
    builder = source.split("function buildTaskDeliveryFromRun", 1)[1].split("function taskDeliveryTone", 1)[0]

    assert "taskDeliveryHeadline(run)" in builder
    assert "taskDeliveryDetail(run)" in builder
    assert "run.verification?.summary" not in builder
    assert "已保存到本机" not in source
    assert "已生成`" not in source


def test_workbench_evidence_uses_task_presentation_summaries():
    source = _read("frontend/src/components/Chat/WorkbenchPanel.tsx")
    evidence = source.split("function WorkbenchEvidence", 1)[1].split("function WorkbenchFailureSummary", 1)[0]

    assert "taskRun.presentation?.artifact_summary" in evidence
    assert "taskRun.presentation?.evidence_summary" in evidence
    assert "taskRun.evidence" not in evidence
    assert "taskRun.actions" not in evidence
    assert "taskRun.verification?.checks" not in evidence
    assert "files_changed" not in evidence
    assert "commands_run" not in evidence
    assert "artifacts.map((item) => item.path)" not in evidence


def test_task_status_badge_uses_presentation_not_raw_failure_summary():
    source = _read("frontend/src/components/Chat/MessageMetaBadges.tsx")
    badge = source.split("function TaskRunStatusBadge", 1)[1].split("function humanBadgeDetail", 1)[0]

    assert "taskRun.presentation?.detail" in badge
    assert "taskRun.presentation?.evidence_summary" in badge
    assert "taskRun.failure?.summary" not in badge
    assert "taskRun.verification?.summary" not in badge


def test_task_outcome_followup_rows_use_display_text_not_prompt_parsing():
    outcome = _read("frontend/src/components/Chat/TaskOutcomePanel.tsx")
    delivery = _read("frontend/src/components/Chat/TaskDeliveryCard.tsx")
    message_list = _read("frontend/src/components/Chat/MessageList.tsx")
    workbench = _read("frontend/src/components/Chat/WorkbenchPanel.tsx")
    store = _read("frontend/src/stores/chatStore.ts")

    assert "display_text" in store
    assert "payloadText" in store
    assert "buildVerifyDisplayText" in outcome
    assert "buildSplitSmallDisplayText" in outcome
    assert "taskOutcomeActionPayloadText(message, \"verify\")" in message_list
    assert "taskOutcomeActionPayloadText(message, \"split_small\")" in message_list
    assert "buildDeliveryActionDisplayText" in delivery
    assert "buildWorkbenchFollowupDisplayText" in workbench
    assert "displayText: buildDeliveryActionDisplayText(item, action)" in message_list
    assert "deliveryActionPayloadText(item, action)" in message_list
    assert "displayText: buildVerifyDisplayText(message)" in message_list
    assert "displayText: buildSplitSmallDisplayText(message)" in message_list
    assert "displayText: buildWorkbenchFollowupDisplayText(label, path)" in workbench
    assert "action.prompt || label" in workbench
    assert "buildDeliveryActionPrompt" not in delivery
    assert "buildDeliveryActionPrompt" not in message_list
    assert "buildVerifyPrompt" not in outcome
    assert "buildVerifyPrompt" not in message_list
    assert "buildSplitSmallPrompt" not in outcome
    assert "buildSplitSmallPrompt" not in message_list
    assert "直接执行这个动作" not in delivery
    assert "必须实际运行检查命令或文件存在性检查" not in delivery
    assert "必须实际运行检查命令或文件存在性检查" not in outcome
    assert "最小可验证动作" not in outcome
    assert "function buildFollowupPrompt" not in workbench
    assert "继续处理上一次任务" not in workbench
    assert "直接执行，不要写长解释" not in workbench
    assert 'displayText: "产品体检"' in workbench
    assert 'displayText: "启动检查"' in workbench
    assert 'displayText: "核心路径检查"' in workbench
    assert "compactUserActionText" not in outcome
    assert "extractPromptLabel" not in outcome


def test_frontend_task_evidence_is_humanized_before_rendering():
    utils = _read("frontend/src/components/Chat/taskResultUtils.ts")
    badge = _read("frontend/src/components/Chat/MessageMetaBadges.tsx")
    outcome = _read("frontend/src/components/Chat/TaskOutcomePanel.tsx")
    cards = _read("frontend/src/components/Chat/TaskResultCards.tsx")

    assert "export function humanTaskEvidenceText" in utils
    assert "export function humanTaskEvidenceList" in utils
    for source in (utils, badge, outcome, cards):
        assert "code_engineer" not in source
        assert "shell_exec" not in source
        assert "shell_readonly" not in source
        assert "filesystem_" not in source
        assert "web_fetch" not in source
        assert "web_search" not in source
        assert "tool_call" not in source
    assert "humanTaskEvidenceList" not in outcome
    assert "humanTaskEvidenceList" in cards
    assert "run.evidence" not in outcome
    assert "taskRunArtifactPaths" not in outcome
    assert "taskStatusLabel" not in outcome
    assert "const failures = uniqueStrings([" not in outcome
    assert "const failures = uniqueStrings([" not in cards
    assert "const checks = uniqueStrings([" not in cards


def test_task_detail_toggle_uses_product_language_not_raw_reply_terms():
    brief = _read("frontend/src/components/Chat/TaskBrief.tsx")
    message_list = _read("frontend/src/components/Chat/MessageList.tsx")
    styles = _read("frontend/src/styles.css")
    combined = "\n".join([brief, message_list, styles])

    assert "查看执行详情" in brief
    assert "收起执行详情" in brief
    assert "detailsOpen" in message_list
    assert "task-detail-reply" in message_list
    assert ".task-detail-reply" in styles
    for forbidden in (
        "查看完整回复",
        "收起完整回复",
        "rawReplyOpen",
        "task-raw-reply",
        "hasRaw",
        "onToggleRaw",
    ):
        assert forbidden not in combined


def test_frontend_task_status_does_not_parse_reply_text():
    utils = _read("frontend/src/components/Chat/taskResultUtils.ts")
    outcome = _read("frontend/src/components/Chat/TaskOutcomePanel.tsx")
    cards = _read("frontend/src/components/Chat/TaskResultCards.tsx")
    combined = "\n".join([utils, outcome, cards])

    assert "export function normalizeTaskStatus(status: string)" in utils
    assert "normalizeTaskStatus(taskRun.status || \"unknown\", taskRun.user_result" not in outcome
    assert "normalizeTaskStatus(run.status || \"unknown\", run.user_result" not in outcome
    assert "normalizeTaskStatus(run.status || \"unknown\", run.user_result" not in cards
    for text in (
        "工具调用陷入重复",
        "模型未能收敛",
        "被标记为 stalled",
        "任务被标记为 stalled",
        "这轮没有真正动手",
        "没有把结果综合成最终答案",
    ):
        assert text not in combined


def test_frontend_components_do_not_branch_on_internal_stalled_status():
    sources = "\n".join([
        _read("frontend/src/components/Chat/TaskOutcomePanel.tsx"),
        _read("frontend/src/components/Chat/TaskResultCards.tsx"),
        _read("frontend/src/components/Chat/WorkbenchPanel.tsx"),
        _read("frontend/src/components/Chat/MessageMetaBadges.tsx"),
    ])

    assert '"stalled"' not in sources
    assert "stalled:" not in sources
    assert "status === \"stalled\"" not in sources
    assert "normalizeTaskStatus" in _read("frontend/src/components/Chat/taskResultUtils.ts")


def test_task_result_cards_do_not_recreate_task_presentation_copy():
    cards = _read("frontend/src/components/Chat/TaskResultCards.tsx")

    assert "taskPresentationHeadline(run" in cards
    assert "taskPresentationDetail(run" in cards
    assert "taskPresentationTone(run" in cards
    assert "function taskRunHeadline" not in cards
    assert "taskPresentationDetail(run, run.user_result" not in cards
    assert "run.user_result || run.objective" not in cards
    assert "run.user_result || message.text" not in cards
    for text in (
        "代码任务已处理",
        "代码任务待确认",
        "代码任务没跑通",
        "浏览器动作已完成",
        "结果待确认",
        "搜索没跑通",
    ):
        assert text not in cards


def test_generic_task_work_card_uses_task_presentation_summaries():
    cards = _read("frontend/src/components/Chat/TaskResultCards.tsx")
    generic_builder = cards.split("function buildTaskWorkFromRun", 1)[1].split("function taskPresentationHeadline", 1)[0]

    assert "run.presentation?.artifact_summary" in generic_builder
    assert "run.presentation?.evidence_summary" in generic_builder
    assert "run.evidence" not in generic_builder
    assert "run.actions" not in generic_builder
    assert "run.failure" not in generic_builder
    assert "run.verification?.checks" not in generic_builder
    assert "files_read" not in generic_builder
    assert "files_changed" not in generic_builder
    assert "commands_run" not in generic_builder
    assert "browser_actions" not in generic_builder


def test_code_change_card_uses_task_run_public_fields_not_raw_evidence_buckets():
    cards = _read("frontend/src/components/Chat/TaskResultCards.tsx")
    code_builder = cards.split("export function buildTaskCodeChange", 1)[1].split("export function TaskResearchCard", 1)[0]

    assert "run.artifacts" in code_builder
    assert "run.verification?.checks" in code_builder
    assert "run.failure?.evidence" in code_builder
    assert "run.evidence" not in code_builder
    assert "files_changed" not in code_builder
    assert "evidence.artifacts" not in code_builder
    assert "evidence.verification" not in code_builder
    assert "evidence.failures" not in code_builder


def test_research_card_uses_task_presentation_not_raw_evidence_buckets():
    cards = _read("frontend/src/components/Chat/TaskResultCards.tsx")
    research_builder = cards.split("export function buildTaskResearch", 1)[1].split("export function TaskWorkCard", 1)[0]

    assert "run.presentation?.source_summary" in research_builder
    assert "run.presentation?.activity_summary" in research_builder
    assert "run.evidence" not in research_builder
    assert "web_queries" not in research_builder
    assert "browser_actions" not in research_builder


def test_memory_page_does_not_store_curator_runtime_metrics():
    source = _read("frontend/src/pages/MemoryPage.tsx")

    assert "elapsed_ms" not in source


def test_memory_store_does_not_persist_raw_error_messages():
    source = _read("frontend/src/stores/memoryStore.ts")
    page = _read("frontend/src/pages/MemoryPage.tsx")

    assert "error.message" not in source
    assert "formatMemoryStoreError" in source
    assert "error.message" not in page
    assert "String(error || \"\")" not in page
    assert "raw.slice" not in page
    assert "formatMemoryStoreError" in page


def test_frontend_system_status_type_excludes_model_debug_fields():
    source = _read("frontend/src/stores/systemStore.ts")
    chat_source = _read("frontend/src/pages/ChatPage.tsx")

    for forbidden in (
        "project_root",
        "data_dir",
        "base_url",
        "api_key_configured",
        "fail_count",
        "last_error",
        "last_error_reason",
        "fallback:",
    ):
        assert forbidden not in source
    assert "last_error" not in chat_source


def test_system_status_route_hides_local_runtime_paths():
    source = _read("backend/api/routes/system.py")

    assert '"project_root"' not in source
    assert '"data_dir"' not in source


def test_llm_health_check_route_projects_probe_errors():
    source = _read("backend/api/routes/llm_router.py")

    assert "public_health_check_results" in source
    assert 'return {"results": results}' not in source
    assert 'return {"results": public_health_check_results(results)}' in source


def test_llm_router_has_no_raw_chat_test_endpoint():
    source = _read("backend/api/routes/llm_router.py")

    assert '@router.post("/test")' not in source
    assert "LLMTestRequest" not in source
    assert "rt.llm_router.chat(" not in source


def test_llm_router_has_no_duplicate_providers_alias():
    source = _read("backend/api/routes/llm_router.py")

    assert '@router.get("/providers")' not in source
    assert "async def list_providers" not in source


def test_profile_api_keeps_single_whole_tier_edit_model():
    source = _read("backend/api/routes/profile.py")

    assert '@router.get("")' in source
    assert '@router.get("/{target}")' not in source
    assert '@router.post("/{target}")' not in source
    assert '@router.patch("/{target}")' not in source
    assert '@router.delete("/{target}/line")' not in source
    assert "async def get_one" not in source
    assert "async def add_entry" not in source
    assert "async def replace_substring" not in source
    assert "async def remove_line" not in source


def test_memory_curator_api_exposes_only_status_and_full_run():
    source = _read("backend/api/routes/memory.py")

    assert '@router.get("/curator/stats")' in source
    assert '@router.post("/curator/run")' in source
    assert '@router.post("/curator/consolidate")' not in source
    assert '@router.post("/curator/decay")' not in source
    assert '@router.post("/curator/prune")' not in source
    assert '@router.get("/curator/archived")' not in source


def test_memory_search_has_single_get_contract():
    source = _read("backend/api/routes/memory.py")

    assert '@router.get("/search")' in source
    assert '@router.post("/search")' not in source
    assert "async def search_memory_post" not in source


def test_memory_fact_extraction_and_context_compression_are_not_autonomy_modules():
    runtime_factory = _read("backend/core/runtime_factory.py")
    runtime_context = _read("backend/core/context.py")

    assert not (ROOT / "backend/autonomy/context_compressor.py").exists()
    assert not (ROOT / "backend/autonomy/fact_extractor.py").exists()
    assert "from backend.core.context_compression import ContextCompressor" in runtime_factory
    assert "from backend.memory.fact_extractor import FactExtractor" in runtime_factory
    assert "from backend.autonomy.context_compressor" not in runtime_context
    assert "from backend.autonomy.fact_extractor" not in runtime_context
    assert 'data / "autonomy" / "curator_audit.jsonl"' not in runtime_factory
    assert 'data / "memory" / "curator_audit.jsonl"' in runtime_factory


def test_microtask_runner_is_not_wired_into_runtime_factory():
    source = _read("backend/core/runtime_factory.py")

    assert "AUTONOMY_V2_AUTO_TICK" not in source
    assert "autonomy-v2-tick" not in source
    assert "autonomy-v2-cleanup" not in source
    assert "enable_internal_runtime" not in source
    assert "def _wire_microtask_runner" not in source
    assert "TaskRunner" not in source
    assert "MicroTaskStore" not in source
    assert "WorktreeManager" not in source


def test_microtask_autonomy_system_is_removed_from_product_tree():
    assert not (ROOT / "backend/autonomy").exists()

    removed = [
        "backend/autonomy/__init__.py",
        "backend/autonomy/aci.py",
        "backend/autonomy/failure_event.py",
        "backend/autonomy/llm_patch.py",
        "backend/autonomy/microtask.py",
        "backend/autonomy/task_runner.py",
        "backend/autonomy/task_source.py",
        "backend/autonomy/worktree.py",
        "backend/storage/microtask_store.py",
        "backend/tests/test_aci.py",
        "backend/tests/test_llm_patch.py",
        "backend/tests/test_microtask_store.py",
        "backend/tests/test_task_runner.py",
        "backend/tests/test_task_source.py",
        "backend/tests/test_worktree_manager.py",
    ]

    for relative in removed:
        assert not (ROOT / relative).exists()

    sqlite_backend = _read("backend/memory/sqlite_backend.py")
    failure_event = _read("backend/core/failure_event.py")

    assert "SQLiteMicroTaskStore" not in sqlite_backend
    assert "FailureTaskOutcome" not in failure_event
    assert "FailureTaskOutcomeJournal" not in failure_event
    assert "failure_task_outcomes" not in failure_event


def test_gateway_internal_flag_does_not_wire_internal_runtime():
    source = _read("backend/gateway/server.py")
    build_call = source.split("runtime = build_runtime(", 1)[-1].split(")", 1)[0]

    assert "include_internal_apis" not in source
    assert "internal_apis_enabled" not in source
    assert "ENABLE_INTERNAL_APIS" not in source
    assert "enable_internal_runtime" not in build_call
    assert "enable_internal_runtime=internal_apis_enabled" not in source


def test_product_task_assessment_does_not_special_case_microtasks():
    source = _read("backend/core/task_assessment.py")

    forbidden = [
        "microtask_",
        'tool == "microtask_run"',
        'tool == "microtask_preview"',
        "microtask verified",
        "microtask preview",
    ]

    for marker in forbidden:
        assert marker not in source


def test_memory_list_uses_tree_contract_not_root_get_alias():
    source = _read("backend/api/routes/memory.py")

    assert '@router.get("")' not in source
    assert "async def list_memory" not in source
    assert '@router.get("/tree")' in source


def test_memory_reindex_is_internal_not_product_api():
    source = _read("backend/api/routes/memory.py")
    runtime_factory = _read("backend/core/runtime_factory.py")
    registry = _read("backend/tools/registry.py")

    assert '@router.post("/reindex")' not in source
    assert "async def reindex_memory" not in source
    assert "memory-reindex" in runtime_factory
    assert "_memory_reindex" in registry


def test_sessions_api_does_not_append_messages_directly():
    source = _read("backend/api/routes/sessions.py")

    assert '@router.post("/{session_id}/messages")' not in source
    assert "AddMessageRequest" not in source
    assert "async def add_message" not in source


def test_conversation_api_has_no_id_based_quote_reference_path():
    sources = "\n".join([
        _read("backend/api/schemas.py"),
        _read("backend/api/routes/conversations.py"),
        _read("backend/core/session.py"),
    ])

    forbidden = [
        "referenced_message_id",
        "_build_referenced_prefix",
        "find_message_by_client_id",
        "parent_user_id",
    ]

    for marker in forbidden:
        assert marker not in sources


def test_sessions_api_has_no_single_session_detail_endpoint():
    source = _read("backend/api/routes/sessions.py")

    assert '@router.get("/{session_id}")' not in source
    assert "async def get_session" not in source
    assert '@router.get("/{session_id}/history")' in source


def test_sessions_api_does_not_expose_session_manager_name():
    source = _read("backend/api/routes/sessions.py")

    assert "会话服务暂不可用" in source
    assert "session manager not available" not in source


def test_session_titles_do_not_use_generated_ids_as_product_names():
    source = _read("backend/core/session.py")
    frontend = _read("frontend/src/pages/ChatPage.tsx")

    assert '_DEFAULT_SESSION_NAME = "新对话"' in source
    assert 'name or f"session-' not in source
    assert '{session.name}' in frontend


def test_chat_streaming_surface_hides_tool_detail_panel():
    source = _read("frontend/src/pages/ChatPage.tsx")
    store = _read("frontend/src/stores/chatStore.ts")
    client = _read("frontend/src/api/client.ts")
    route = _read("backend/api/routes/conversations.py")
    styles = _read("frontend/src/styles.css")

    forbidden_source = [
        "StreamingToolBadge",
        "toolLabel",
        "stream-tool-details",
        "tool-calls-strip",
        "处理过程",
    ]
    forbidden_styles = [
        ".stream-tool",
        ".tool-calls-strip",
        ".tool-details",
        ".tool-call-card",
        ".tool-chunk",
    ]
    forbidden_store = [
        "export type StreamingTool",
        "args_preview",
        "result_preview",
        "streaming?.tools",
        "tools: []",
    ]

    for marker in forbidden_source:
        assert marker not in source
    for marker in forbidden_store:
        assert marker not in store
    for marker in forbidden_styles:
        assert marker not in styles
    assert 'if event_type == "turn.tool"' in route
    assert 'return {"ok": payload.get("ok") is not False}' in route
    assert 'return "step"' in route
    assert "tool?: " not in client
    assert "tool: () =>" not in store
    assert "step: () =>" in store


def test_commander_streams_progress_and_task_run_not_raw_task_metadata():
    source = _read("backend/core/commander.py")
    finalization = _read("backend/core/llm_loop_finalization.py")
    store = _read("frontend/src/stores/chatStore.ts")
    page = _read("frontend/src/pages/ChatPage.tsx")

    forbidden = [
        'emit_stream_event("turn.contract"',
        'emit_stream_event("turn.assessment"',
        'emit_stream_event("turn.iteration"',
        "stream_task_metadata",
        "_should_stream_task_metadata",
    ]

    for marker in forbidden:
        assert marker not in source

    assert 'emit_stream_event("turn.task_run"' in source
    assert 'emit_stream_event("turn.text"' not in source
    assert "def finalize_llm_loop" in finalization
    assert "emit_event(\"turn.text\"" in finalization
    assert "_should_stream_task_progress" in source
    assert "phase?: string" not in store
    assert "iteration?: number" not in store
    assert "p.phase" not in store
    assert "p.round" not in store
    assert "streaming?.phase" not in page


def test_commander_does_not_own_text_only_tool_gates():
    source = _read("backend/core/commander.py")
    text_gate = _read("backend/core/llm_loop_text_gate.py")

    assert "handle_text_only_tool_calls" in source
    assert "handle_forced_text_only_skill" in source
    assert "_plain_turn_tool_warned" not in source
    assert "没有针对此任务的专用 skill" not in source
    assert "_plain_turn_tool_warned" in text_gate
    assert "没有针对此任务的专用 skill" in text_gate


def test_task_progress_events_do_not_expose_plan_intent():
    source = _read("backend/core/task_feedback.py")
    store = _read("frontend/src/stores/chatStore.ts")

    assert '"intent": plan.intent' not in source
    assert "plan.intent or" not in source
    assert "intent?: string" not in store
    assert "p.intent" not in store


def test_project_size_audit_counts_tracked_source_not_runtime_artifacts():
    source = _read("backend/core/project_checks.py")
    size_block = source.split('if mode == "size":', 1)[1].split('if mode == "startup":', 1)[0]

    assert "git ls-files" in size_block
    assert "__pycache__" in size_block
    assert "node_modules" in size_block
    assert "dist|build" in size_block
    assert ".venv" in size_block
    assert "find ." not in size_block


def test_sqlite_backend_does_not_reabsorb_memory_node_storage():
    source = _read("backend/memory/sqlite_backend.py")

    forbidden = [
        "class MemoryNode",
        "class SQLiteMemoryBackend",
        "CREATE TABLE IF NOT EXISTS nodes",
        "CREATE TABLE IF NOT EXISTS memory_nodes",
        "INSERT INTO memory_nodes",
        "SELECT * FROM memory_nodes",
        "idx_memory_parent",
        "idx_memory_type",
        "def _decode_memory_row",
        "def _parent_path",
    ]

    for marker in forbidden:
        assert marker not in source


def test_memory_tree_does_not_own_memory_node_sql():
    source = _read("backend/memory/tree.py")

    forbidden = [
        "SELECT COUNT(*) as c FROM memory_nodes",
        "DELETE FROM memory_nodes",
        "ORDER BY created_at ASC LIMIT",
    ]

    for marker in forbidden:
        assert marker not in source


def test_local_artifact_executor_does_not_own_html_templates():
    source = _read("backend/core/local_artifacts.py")

    forbidden = [
        "def build_pomodoro_html",
        "def build_todo_html",
        "def build_calculator_html",
        "def build_notes_html",
        "def build_snake_html",
        "def base_html_head",
        "def local_html_artifact_options",
    ]

    for marker in forbidden:
        assert marker not in source


def test_code_engineer_reuses_project_check_commands():
    source = _read("backend/tools/builtin/code_engineer.py")

    assert "from backend.core.project_checks import project_check_commands" in source
    assert "project_check_commands(\"full\")" in source
    assert '["npm", "run", "check"]' not in source
    assert '"backend/tests", "--disable-warnings"' not in source


def test_code_engineer_context_selection_does_not_embed_reply_quality_phrase_table():
    source = _read("backend/tools/builtin/code_engineer.py")

    forbidden = [
        "work_partner_expectation",
        "_looks_like_chat_surface_code_target",
        "_looks_like_assistant_feedback",
        "工作搭子",
        "工作达子",
        "回复都回复不好",
    ]
    for marker in forbidden:
        assert marker not in source


def test_local_artifact_executor_does_not_own_recent_artifact_actions():
    source = _read("backend/core/local_artifacts.py")

    forbidden = [
        "def run_open_recent_artifact",
        "def run_install_recent_artifact",
        "def run_remove_recent_artifact",
        "def recent_artifact_display_label",
        "def recent_artifact_delete_labels",
        "def recent_artifact_delete_targets",
    ]

    for marker in forbidden:
        assert marker not in source


def test_local_artifact_templates_do_not_execute_tools_or_write_files():
    source = _read("backend/core/local_artifact_templates.py")

    forbidden = [
        "execute_tool",
        "filesystem_write",
        "shell_exec",
        "shell_readonly",
        "browser_screenshot",
        "Path.home()",
    ]

    for marker in forbidden:
        assert marker not in source


def test_local_artifact_actions_do_not_own_templates():
    source = _read("backend/core/local_artifact_actions.py")

    forbidden = [
        "build_local_html_artifact",
        "build_local_markdown_artifact",
        "def build_pomodoro_html",
        "def build_snake_html",
    ]

    for marker in forbidden:
        assert marker not in source


def test_send_message_stub_tool_is_not_registered_or_kept():
    registry = _read("backend/tools/registry.py")
    runtime_tools = _read("backend/core/runtime_tools.py")

    assert not (ROOT / "backend/tools/builtin/send_message.py").exists()
    assert "send_message" not in registry
    assert "send_message" not in runtime_tools


def test_todo_json_tool_is_not_registered_or_kept():
    registry = _read("backend/tools/registry.py")
    runtime_tools = _read("backend/core/runtime_tools.py")
    guardrails = _read("backend/core/tool_guardrails.py")

    assert not (ROOT / "backend/tools/builtin/todo.py").exists()
    assert "make_todo_tool" not in registry
    assert '"todo"' not in runtime_tools
    assert '"todo"' not in guardrails


def test_mcp_wrapper_is_not_wired_into_product_runtime():
    runtime_factory = _read("backend/core/runtime_factory.py")
    gateway = _read("backend/gateway/server.py")
    context = _read("backend/core/context.py")
    config = _read("backend/config.py")

    assert not (ROOT / "backend/tools/mcp_client.py").exists()
    for source in (runtime_factory, gateway, context, config):
        assert "mcp" not in source.lower()


def test_task_contract_does_not_own_result_assessment():
    source = _read("backend/core/task_contract.py")

    forbidden = [
        "class TaskEvidence",
        "class TaskAssessment",
        "def assess_task_result",
        "def collect_task_evidence",
        "_VERIFY_COMMAND_HINT_RE",
        "def _extract_code_engineer_files",
        "def _reply_indicates_blocked",
    ]

    for marker in forbidden:
        assert marker not in source


def test_task_assessment_does_not_treat_code_targets_as_changed_files():
    source = _read("backend/core/task_assessment.py")
    extractor = source.split("def _extract_code_engineer_files", 1)[-1].split(
        "def _has_successful_progress",
        1,
    )[0]

    assert '"target_files"' not in extractor
    assert 'item.get("ok") is not True' in extractor
    assert "def _is_self_report_artifact" in source


def test_task_assessment_does_not_own_contract_inference():
    source = _read("backend/core/task_assessment.py")

    forbidden = [
        "def infer_task_contract",
        "_ACTION_WORDS_CN",
        "_ARTIFACT_MARKERS",
        "_BROWSER_MARKERS",
        "_asks_to_mutate_code",
        "_looks_like_capability_question",
    ]

    for marker in forbidden:
        assert marker not in source


def test_task_contract_does_not_own_interpreter_rules():
    source = _read("backend/core/task_contract.py")

    forbidden = [
        "import re",
        "re.compile",
        "_ACTION_WORDS",
        "_RESEARCH_MARKERS",
        "_ARTIFACT_MARKERS",
        "_BROWSER_MARKERS",
        "_LOCAL_FILE_PATH_RE",
        "def _looks_like",
        "def _asks_",
        "def _has_action",
        "def infer_task_contract",
        "task_interpreter",
    ]

    for marker in forbidden:
        assert marker not in source


def test_task_interpreter_does_not_own_prompt_formatting_or_assessment():
    source = _read("backend/core/task_interpreter.py")

    forbidden = [
        "def format_task_contract_for_prompt",
        "class TaskContract:",
        "class TaskAssessment",
        "def assess_task_result",
        "TaskRun",
    ]

    for marker in forbidden:
        assert marker not in source


def test_task_interpreter_keeps_signal_collection_out_of_contract_builder():
    source = _read("backend/core/task_interpreter.py")
    start = source.index("def infer_task_contract")
    end = source.index("def _has_action")
    infer_source = source[start:end]

    assert "class TaskSignals" in source
    assert "def _collect_task_signals" in source

    forbidden = [
        "has_action =",
        "has_pasted_data =",
        "wants_research =",
        "wants_weather =",
        "wants_browser =",
        "wants_code =",
        "wants_code_mutation =",
        "code_target_hit =",
    ]

    for marker in forbidden:
        assert marker not in infer_source


def test_task_interpreter_centralizes_marker_matching_helpers():
    source = _read("backend/core/task_interpreter.py")

    assert "def _normal_forms" in source
    assert "def _has_any_marker" in source
    assert "def _has_compact_marker" in source
    assert "def _has_lowered_marker" in source
    assert source.count("any(marker in") <= 3
    assert source.count('re.sub(r"\\s+"') == 1


def test_task_interpreter_centralizes_simple_signal_markers():
    source = _read("backend/core/task_interpreter.py")
    start = source.index("def _collect_task_signals")
    end = source.index("def infer_task_contract")
    collect_source = source[start:end]

    assert "class SignalMarkerRule" in source
    assert "_SIGNAL_MARKER_RULES" in source
    assert "def _collect_marker_signals" in source
    assert "marker_signals = _collect_marker_signals(raw)" in collect_source

    forbidden = [
        "_has_any_marker(raw, _WEATHER_MARKERS)",
        "_has_any_marker(raw, _BROWSER_MARKERS)",
        "_has_any_marker(raw, _MEMORY_SEARCH_MARKERS)",
        "_has_any_marker(raw, _SYSTEM_STATUS_MARKERS)",
        "_has_any_marker(raw, _ARTIFACT_MARKERS)",
        "_has_any_marker(raw, _DELETE_ARTIFACT_MARKERS)",
        "_has_any_marker(raw, _LOCAL_FILE_MARKERS)",
    ]

    for marker in forbidden:
        assert marker not in collect_source


def test_task_interpreter_reuses_project_check_planner():
    source = _read("backend/core/task_interpreter.py")

    assert "extract_project_check_request" in source
    assert "_NON_MUTATING_CHECK_MARKERS" not in source
    assert "_ACTUAL_USAGE_VALIDATION_MARKERS" not in source


def test_task_interpreter_reuses_git_status_planner():
    source = _read("backend/core/task_interpreter.py")
    helper = source.split("def _looks_like_git_status_or_commit_advice", 1)[1].split(
        "def _has_project_code_target",
        1,
    )[0]

    assert "extract_git_status_request" in source
    assert "extract_git_status_request(text) is not None" in helper
    assert "工作区干净吗" not in helper
    assert "提交当前改动" not in helper


def test_static_intent_cleanup_does_not_have_phrase_specific_route():
    interpreter = _read("backend/core/task_interpreter.py")
    code_planning = _read("backend/core/code_task_planning.py")
    local_action_planning = _read("backend/core/local_action_planning.py")
    project_checks = _read("backend/core/project_checks.py")

    assert not (ROOT / "backend/core/code_request_signals.py").exists()
    assert "looks_like_static_intent_cleanup_request" not in interpreter
    assert "looks_like_static_intent_cleanup_request" not in code_planning
    assert "static_intent_cleanup" not in local_action_planning
    assert "static_intent_cleanup" not in project_checks
    assert "def _asks_to_clean_static_intents" not in interpreter
    assert "def _is_static_intent_cleanup_request" not in code_planning


def test_reply_repair_routing_does_not_depend_on_user_complaint_phrases():
    sources = "\n".join([
        _read("backend/core/task_interpreter.py"),
        _read("backend/core/code_task_planning.py"),
    ])

    forbidden = [
        "回复都回复不好",
        "聊天只能力",
        "聊天智能力",
        "回复弱智",
        "不像工作搭子",
    ]
    for marker in forbidden:
        assert marker not in sources


def test_assistant_feedback_routing_is_shared_not_inline_phrase_filters():
    interpreter = _read("backend/core/task_interpreter.py")
    local_actions = _read("backend/core/local_action_planning.py")

    assert "from backend.core.user_feedback import looks_like_assistant_work_feedback" in interpreter
    assert "from backend.core.user_feedback import looks_like_assistant_work_feedback" in local_actions
    assert "return looks_like_assistant_work_feedback(text)" in interpreter
    assert "looks_like_assistant_work_feedback(lowered)" in local_actions

    forbidden = [
        "让你处理",
        "结果你",
        "你越修",
        "越修越大",
    ]
    for marker in forbidden:
        assert marker not in interpreter
        assert marker not in local_actions


def test_task_interpreter_has_thread_coordination_boundary():
    source = _read("backend/core/task_interpreter.py")
    code_planning = _read("backend/core/code_task_planning.py")

    assert "def looks_like_thread_coordination_notice" in source
    assert "会话名称" in source
    assert "误当成本地任务" in source
    assert "looks_like_thread_coordination_notice(raw)" in code_planning
    assert "def _looks_like_thread_coordination_notice" not in code_planning


def test_code_task_planning_reuses_interpreter_planning_boundary():
    source = _read("backend/core/code_task_planning.py")

    assert "looks_like_planning_or_advice_only_request(raw)" in source
    assert "def _is_plan_or_advice_only_request" not in source


def test_task_interpreter_centralizes_task_contract_construction():
    source = _read("backend/core/task_interpreter.py")

    assert "def _contract" in source
    assert source.count("TaskContract(") == 1


def test_task_interpreter_uses_contract_draft_for_execution_assembly():
    source = _read("backend/core/task_interpreter.py")
    start = source.index("def infer_task_contract")
    end = source.index("def _has_action")
    infer_source = source[start:end]

    assert "class TaskContractDraft" in source
    assert "draft = TaskContractDraft()" in infer_source

    forbidden = [
        "capabilities: list[str] = []",
        "preferred_tools: list[str] = []",
        "checks: list[str] = []",
        'kind = "chat"',
        'reason = "ordinary conversational turn"',
        "requires_tools = False",
        "verification_required = False",
    ]

    for marker in forbidden:
        assert marker not in infer_source


def test_task_interpreter_keeps_capability_application_out_of_main_builder():
    source = _read("backend/core/task_interpreter.py")
    start = source.index("def infer_task_contract")
    end = source.index("def _has_action")
    infer_source = source[start:end]

    assert "class CapabilityRule" in source
    assert "_CAPABILITY_SIGNAL_RULES" in source
    assert "def _apply_signal_rules" in source
    assert "def _contract_from_draft" in source
    assert "_apply_signal_rules(signals, draft)" in infer_source
    assert "return _contract_from_draft(signals, draft)" in infer_source

    forbidden = [
        "if signals.wants_research",
        "if signals.wants_weather",
        "if signals.wants_browser",
        "if signals.wants_memory_search",
        "if signals.wants_system_status",
        "if signals.wants_failure_reflection",
        "draft.add_capability",
        "draft.preferred_tools",
        "draft.checks",
        "draft.requires_tools",
        "draft.verification_required",
        "draft.reason",
    ]

    for marker in forbidden:
        assert marker not in infer_source


def test_commander_does_not_own_local_doc_shortcuts_or_reference_docs():
    source = _read("backend/core/commander.py")

    forbidden = [
        "LOCAL_DOC_SHORTCUTS",
        "check_local_doc",
        "_check_local_doc",
        "_LOCAL_DOC_SHORTCUTS",
        "Hermes-style",
        "OpenClaw",
        "OpenHuman",
    ]

    for marker in forbidden:
        assert marker not in source
