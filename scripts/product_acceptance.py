#!/usr/bin/env python3
"""Run the product acceptance gate for LengXiaobei.

This is intentionally scenario-based instead of file-size or module-based.
Each scenario maps to a real product promise that should stay true while the
execution kernel is rebuilt.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Command:
    argv: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    name: str
    promise: str
    commands: tuple[Command, ...]


def _python() -> str:
    venv_python = ROOT / ".venv" / "bin" / "python3"
    if venv_python.exists():
        return str(venv_python)
    return sys.executable


PYTHON = _python()

SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        name="startup_workbench",
        promise="make dev starts a usable backend/frontend workbench",
        commands=(
            Command((PYTHON, "-m", "pytest", "backend/tests/test_dev_startup_contract.py", "-q")),
            Command((PYTHON, "scripts/check_dev_runtime.py")),
            Command(("npm", "run", "build", "--prefix", "frontend")),
        ),
    ),
    Scenario(
        name="session_isolation",
        promise="one session cannot drain or pollute another session",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_conversations_route.py::test_conversation_route_uses_explicit_session_id_not_global_active",
                    "backend/tests/test_conversations_route.py::test_conversation_turns_share_session_without_pk_collision",
                    "backend/tests/test_conversations_route.py::test_conversation_route_persists_user_display_text_without_changing_prompt",
                    "backend/tests/test_frontend_chat_queue.py",
                    "backend/tests/test_task_planner.py::test_other_session_lookup_routes_to_memory_search",
                    "backend/tests/test_task_planner.py::test_rhetorical_other_session_complaint_stays_chat",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="archive_recovery",
        promise="archived sessions hide from normal workbench lists, restore with history intact",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_api_integration.py::test_session_archive_hides_restores_and_preserves_history",
                    "backend/tests/test_session_manager.py::test_archive_session_hides_without_deleting_history",
                    "backend/tests/test_session_store.py::test_session_store_chat_session_crud_and_active_flag",
                    "backend/tests/test_conversations_route.py::test_conversation_route_rejects_archived_session_turns",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="memory_workbench",
        promise="memory search and care stay usable without exposing storage internals",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_memory_tree.py::test_memory_tree_crud_and_vector_search",
                    "backend/tests/test_memory_routes_helpers.py::test_strip_heavy_removes_embedding_arrays",
                    "backend/tests/test_memory_routes_helpers.py::test_annotate_matches_handles_cjk_substrings",
                    "backend/tests/test_memory_routes_helpers.py::test_public_curator_report_hides_runtime_metrics",
                    "backend/tests/test_memory_phase1.py::test_search_sessions_uses_fts5_for_long_queries",
                    "backend/tests/test_memory_phase1.py::test_search_sessions_falls_back_for_short_cjk_queries",
                    "backend/tests/test_architecture_boundaries.py::test_memory_search_has_single_get_contract",
                    "backend/tests/test_architecture_boundaries.py::test_memory_curator_api_exposes_only_status_and_full_run",
                    "backend/tests/test_architecture_boundaries.py::test_memory_page_does_not_store_curator_runtime_metrics",
                    "backend/tests/test_architecture_boundaries.py::test_memory_store_does_not_persist_raw_error_messages",
                    "backend/tests/test_architecture_boundaries.py::test_memory_list_uses_tree_contract_not_root_get_alias",
                    "backend/tests/test_architecture_boundaries.py::test_memory_reindex_is_internal_not_product_api",
                    "backend/tests/test_task_run.py::test_task_run_projects_memory_search_evidence_for_frontend",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="plain_chat",
        promise="ordinary replies stay direct and do not expose tool-loop terms",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_chat_turn.py",
                    "backend/tests/test_task_run.py::test_answered_chat_run_stays_plain_for_frontend",
                    "backend/tests/test_task_planner.py::test_plan_first_request_does_not_enter_code_engineer",
                    "backend/tests/test_task_planner.py::test_plan_artifact_request_still_executes_local_delivery",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="local_execution",
        promise="local commands and project checks execute, verify, and report evidence",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_bounded_execution_flow.py::test_direct_shell_command_runs_tool_and_closes_loop",
                    "backend/tests/test_bounded_execution_flow.py::test_project_check_runs_bounded_verification_without_llm_loop",
                    "backend/tests/test_bounded_execution_flow.py::test_product_review_quick_action_runs_checks_without_inventing_three_issues",
                    "backend/tests/test_bounded_execution_flow.py::test_model_status_question_runs_local_status_not_research",
                    "backend/tests/test_bounded_execution_flow.py::test_project_size_question_runs_size_audit_not_plain_chat",
                    "backend/tests/test_bounded_execution_flow.py::test_startup_check_quick_action_runs_startup_gate",
                    "backend/tests/test_bounded_execution_flow.py::test_core_path_quick_action_runs_full_project_check",
                    "backend/tests/test_bounded_execution_flow.py::test_project_check_surfaces_failed_test_command_as_evidence",
                    "backend/tests/test_commander_fallback.py::test_local_file_read_executes_and_closes_loop",
                    "backend/tests/test_commander_fallback.py::test_local_file_read_summarizes_when_user_asks_what_it_does",
                    "backend/tests/test_commander_fallback.py::test_local_file_read_failure_is_blocked_not_fake_success",
                    "backend/tests/test_commander_fallback.py::test_local_file_read_none_result_is_blocked_not_completed",
                    "backend/tests/test_commander_fallback.py::test_local_file_read_wrapped_none_result_is_blocked_not_completed",
                    "backend/tests/test_commander_fallback.py::test_local_file_read_top_level_error_is_blocked_not_completed",
                    "backend/tests/test_general_task_reply.py::test_general_task_reply_compacts_raw_command_dump_and_permission_tail",
                    "backend/tests/test_llm_loop_text.py::test_text_only_bare_action_question_after_observations_gets_reprompt",
                    "backend/tests/test_llm_loop_text.py::test_deferred_bare_action_question_at_round_limit_drops_choice_tail",
                    "backend/tests/test_task_run.py::test_public_task_run_contract_preserves_complete_execution_loop",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="code_change_verification",
        promise="code-change requests must produce real source changes or a verified failure",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_code_engineer_tool.py::test_code_engineer_retries_after_no_change_plan_and_then_verifies",
                    "backend/tests/test_code_engineer_tool.py::test_code_engineer_task_runs_once_and_reports_changed_files",
                    "backend/tests/test_code_engineer_tool.py::test_code_engineer_task_blocks_when_no_real_code_change",
                    "backend/tests/test_code_engineer_tool.py::test_code_engineer_task_blocks_when_verification_fails_after_changes",
                    "backend/tests/test_code_engineer_tool.py::test_code_engineer_reply_does_not_claim_done_when_verification_failed",
                    "backend/tests/test_code_engineer_tool.py::test_static_intent_cleanup_uses_code_engineer_not_boundary_check",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="browser_artifact_delivery",
        promise="browser work and local artifacts produce user-openable results",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_bounded_execution_flow.py::test_explicit_browser_search_runs_tool_and_closes_loop",
                    "backend/tests/test_local_artifacts_flow.py::test_local_html_artifact_writes_verifies_and_closes_loop",
                    "backend/tests/test_local_artifacts_flow.py::test_local_html_artifact_installs_desktop_launcher_when_requested",
                    "backend/tests/test_local_artifacts_flow.py::test_recent_artifact_install_writes_launcher_and_chmods",
                    "backend/tests/test_local_artifacts_flow.py::test_recent_artifact_open_runs_shell_open",
                    "backend/tests/test_local_artifacts_flow.py::test_recent_artifact_remove_deletes_targets",
                    "backend/tests/test_local_artifacts_flow.py::test_recent_html_artifact_revision_writes_visible_update_and_reopens",
                    "backend/tests/test_local_artifacts_flow.py::test_recent_artifact_open_failure_uses_product_target_label",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="research_evidence",
        promise="latest-news requests run real web evidence paths instead of stale generic answers",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_fast_research.py::test_fast_research_ai_news_uses_bounded_feeds_without_llm_loop",
                    "backend/tests/test_fast_research.py::test_fast_research_non_ai_news_falls_back_to_single_web_search",
                    "backend/tests/test_conversations_route.py::test_conversation_route_keeps_fast_research_as_plain_answer",
                    "backend/tests/test_turn_result.py::test_public_turn_result_keeps_fast_research_as_inline_answer",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="model_availability",
        promise="only verified usable models are selectable on the workbench",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_llm_router_select.py::test_select_primary_rejects_unusable_provider",
                    "backend/tests/test_llm_router_select.py::test_select_primary_accepts_verified_provider",
                    "backend/tests/test_llm_router_status.py::test_auth_failure_marks_provider_unusable",
                    "backend/tests/test_api_error_shapes.py::test_llm_status_hides_provider_debug_fields",
                    "backend/tests/test_api_error_shapes.py::test_llm_health_check_hides_provider_debug_fields",
                    "backend/tests/test_architecture_boundaries.py::test_model_switcher_only_lists_verified_usable_models",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="frontend_product_boundary",
        promise="the workbench renders product state without internal implementation noise",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_architecture_boundaries.py::test_product_frontend_depends_on_task_run_not_raw_task_metadata",
                    "backend/tests/test_architecture_boundaries.py::test_product_frontend_does_not_use_internal_trace_naming_for_actions",
                    "backend/tests/test_architecture_boundaries.py::test_frontend_message_state_does_not_store_internal_turn_metrics",
                    "backend/tests/test_architecture_boundaries.py::test_chat_action_components_do_not_surface_raw_error_messages",
                    "backend/tests/test_architecture_boundaries.py::test_task_outcome_panel_uses_structured_failure_not_technical_keyword_buckets",
                    "backend/tests/test_architecture_boundaries.py::test_task_outcome_primary_action_comes_from_task_run_presentation",
                    "backend/tests/test_architecture_boundaries.py::test_workbench_surfaces_failure_reason_without_internal_failure_labels",
                    "backend/tests/test_architecture_boundaries.py::test_workbench_delivery_summary_uses_task_presentation",
                    "backend/tests/test_architecture_boundaries.py::test_task_delivery_card_uses_task_presentation_for_summary",
                    "backend/tests/test_architecture_boundaries.py::test_workbench_evidence_uses_task_presentation_summaries",
                    "backend/tests/test_architecture_boundaries.py::test_task_status_badge_uses_presentation_not_raw_failure_summary",
                    "backend/tests/test_architecture_boundaries.py::test_task_outcome_followup_rows_use_display_text_not_prompt_parsing",
                    "backend/tests/test_architecture_boundaries.py::test_frontend_task_evidence_is_humanized_before_rendering",
                    "backend/tests/test_architecture_boundaries.py::test_frontend_task_status_does_not_parse_reply_text",
                    "backend/tests/test_architecture_boundaries.py::test_frontend_components_do_not_branch_on_internal_stalled_status",
                    "backend/tests/test_architecture_boundaries.py::test_task_result_cards_do_not_recreate_task_presentation_copy",
                    "backend/tests/test_architecture_boundaries.py::test_generic_task_work_card_uses_task_presentation_summaries",
                    "backend/tests/test_architecture_boundaries.py::test_code_change_card_uses_task_run_public_fields_not_raw_evidence_buckets",
                    "backend/tests/test_architecture_boundaries.py::test_research_card_uses_task_presentation_not_raw_evidence_buckets",
                    "backend/tests/test_architecture_boundaries.py::test_task_detail_toggle_uses_product_language_not_raw_reply_terms",
                    "backend/tests/test_architecture_boundaries.py::test_product_frontend_does_not_name_reference_agents",
                    "backend/tests/test_architecture_boundaries.py::test_session_titles_do_not_use_generated_ids_as_product_names",
                    "-q",
                )
            ),
        ),
    ),
    Scenario(
        name="failure_learning",
        promise="failed work is journaled as repair evidence without leaking internals",
        commands=(
            Command(
                (
                    PYTHON,
                    "-m",
                    "pytest",
                    "backend/tests/test_conversations_route.py::test_conversation_route_auto_journals_blocked_task_run",
                    "backend/tests/test_conversations_route.py::test_record_failure_event_route_writes_user_feedback",
                    "backend/tests/test_conversations_route.py::test_public_failure_feedback_rejects_internal_failure_sources",
                    "backend/tests/test_failure_event.py::test_classify_failure_event_maps_missing_verification_to_task_assessment",
                    "backend/tests/test_failure_event.py::test_ui_misleading_failure_uses_frontend_build_verifier",
                    "backend/tests/test_failure_event.py::test_repair_task_for_failure_turns_classification_into_small_fix_task",
                    "backend/tests/test_failure_event.py::test_make_failure_event_persists_repair_evidence",
                    "backend/tests/test_failure_event.py::test_failure_event_journal_appends_jsonl_and_reads_recent",
                    "backend/tests/test_architecture_boundaries.py::test_frontend_user_failure_signals_are_recorded_for_learning",
                    "backend/tests/test_conversations_stream.py::test_stream_endpoint_handles_commander_exception",
                    "backend/tests/test_gateway_websocket.py::test_websocket_turn_exception_returns_safe_response_and_failure_event",
                    "-q",
                )
            ),
        ),
    ),
)


def run_command(command: Command) -> int:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    print(f"$ {' '.join(command.argv)}", flush=True)
    proc = subprocess.run(command.argv, cwd=ROOT, env=env, text=True, check=False)
    return proc.returncode


def main() -> int:
    failed: list[str] = []
    print("LengXiaobei product acceptance gate")
    print(f"root: {ROOT}")
    print()

    for scenario in SCENARIOS:
        print(f"== {scenario.name}: {scenario.promise}", flush=True)
        for command in scenario.commands:
            code = run_command(command)
            if code != 0:
                failed.append(scenario.name)
                print(f"FAILED {scenario.name} with exit code {code}", flush=True)
                break
        else:
            print(f"OK {scenario.name}", flush=True)
        print()

    if failed:
        print("Acceptance failed:")
        for name in failed:
            print(f"- {name}")
        return 1

    print("Acceptance passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
