"""HB-39: every n8n workflow the migration plan marks PORT has a test that proves it.

The scenarios live beside the code they exercise (fake HealthHub, fake Home Assistant,
scripted model). This file ties each PORT row to them, so a workflow cannot lose its proof
by a test being renamed or removed. The plan directory is not in git: the rows are kept here
and compared with the document whenever it is present, as HG-07 does for the ABSORB rows.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import re

import pytest

TESTS = Path(__file__).parent
PLAN_DOC = Path(os.environ.get("HEALTH_BEE_PLAN_DIR", TESTS.parents[1] / "health-bee-plan")) \
    / "11-n8n-full-migration.md"

# n8n workflow ids of the row -> "module: test, test" (module without the test_health_ prefix).
PORTED: dict[tuple[str, ...], tuple[str, ...]] = {
    ("dietcoachChat01",): (  # Matrix chat agent
        "chat: test_tool_call_executes_and_saves_one_writes_line, "
        "test_images_are_analysed_and_saved_as_photo_note",
        "matrix: test_linked_person_in_their_health_room_uses_health_chat_and_replies_there"),
    ("dietcoachDataT01",): (  # data tool
        "tools_write_b1: test_each_action_calls_healthhub_with_the_contract_route_and_body",
        "tools_write_b2: test_each_action_calls_healthhub_with_the_contract_route_and_body",
        "tools_read_a: test_each_read_tool_calls_its_route_and_returns_the_fixture_shape"),
    ("dietcoachMorn01",): (
        "morning: test_new_weigh_in_logs_weight_saves_morning_report_and_one_trimmed_brief",),
    ("dietcoachEve001",): (
        "evening: test_evening_recompute_before_run_saves_report_and_dm, "
        "test_dinner_proposal_validated_posted_and_never_calls_dinner_set",),
    ("dietcoachFinal01",): ("sync_pebble: test_finalise_days_config_extra_refresh_and_dry_run",),
    ("dietcoachGarmin1",): (
        "sync_garmin: test_fake_home_assistant_ingests_exact_golden_payloads, "
        "test_repeat_run_is_idempotent_and_refresh_is_hourly",),
    ("2pqHDNWPC0ZXCfS7",): (
        "sync_pebble: test_golden_pebble_payloads_all_five_endpoints_and_idempotency",),
    ("dietcoachInsight1",): (
        "routines_misc: test_insights_puts_eight_tabs_per_person_with_stable_keys",),
    ("jDr60DsTHtTB4ap6",): (
        "routines_misc: test_reminders_claim_message_sent_and_no_due_skips",),
    ("1tXl1rs6Cn5bcDNX",): (  # period tool
        "tools_write_b2: test_cycle_writes_round_trip_and_auto_log_honours_tracking_and_existing_log",),
    ("0qy0eweoMT1sg3s0",): (  # pebble tool
        "tools_read_a: test_wellness_includes_derived_only_when_asked",),
    ("XSAoJIpdFXo5yxeI",): (  # lifebot Matrix chat agent
        "journal: test_journal_crud_visibility_and_partner_read_only, "
        "test_accomplishments_about_and_secret_rejection",
        "lifehub_log: test_each_log_action_calls_its_healthhub_route_with_person_and_contract_body",
        "about_history: test_reflection_writes_revision_activity_diff_and_revert_restores"),
    ("WhggNoNGzmxCPysm",): (  # Life Hub Daily Insights
        "about_history: test_lifehub_insight_put_and_dry_run",
        "lifehub_compat: test_daily_insights_runs_the_lifehub_insights_routine"),
    ("kR4p3MikG7icWbJF",): (  # detailed data analysis
        "reports_detailed: test_detailed_report_markdown_sections_metrics_cycle_and_determinism",),
    ("gK0TWolzL85wUajRoewL7",): (  # Period Analysis
        "routines_misc: test_cycle_auto_log_only_active_and_none_today, "
        "test_cycle_refresh_webhook_runs_real_cycle_handler",),
    ("8xffD9FYKSuV4FQF",): (  # Dr. Bot
        "pii: test_external_endpoint_maps_outbound_restores_reply_save_and_note, "
        "test_tool_arguments_restored_before_execution_and_results_remapped",
        "lifehub_compat: test_chat_and_doctor_route_to_a_hale_turn"),
    ("_GECaCFg23dTRbJTGZwyx",): (  # Meal Planner batch operations
        "tools_write_b1: test_writes_land_in_fake_state_and_round_trip",),
    ("jZcrcjDDVwyArGY6",): (  # Meal Planner auto generate
        "meal_week: test_seven_proposals_repeats_dropped_in_code_then_refilled, "
        "test_meal_autogen_webhook_token_enabled_person_week_and_dedupe",),
    ("p2ZeMy4vYmmVZIoi",): (  # medi-diet-mcp
        "hive_actions: test_knowledge_search_is_scoped_to_visible_documents, "
        "test_mcp_read_token_sees_read_health_actions_only",),
    ("sq9GRLBu22BhxUxzCINxD", "cDnNuBxHqMUCd8HJN8uY7"): (  # PostgreSQL Health MCP
        "hive_actions: test_healthhub_reads_and_plan_week_use_the_fake",),
    ("jQZioRcb5uInaG9N",): (  # meal plan MCP
        "hive_actions: test_healthhub_reads_and_plan_week_use_the_fake",),
    ("irRe3isa63XaSDhp",): (  # pebble-trainer-agent
        "pebble_webhook: test_golden_request_returns_schema_valid_reply_and_model_call",),
    ("X3Bgt52vW7ZG8fYm",): (  # shopping-agent, its food rules
        "principles: test_anti_inflammatory_ports_the_shopping_agent_food_rules",),
}


def _tests_in(module: str) -> set[str]:
    tree = ast.parse((TESTS / f"test_health_{module}.py").read_text(encoding="utf-8"))
    return {node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


@pytest.mark.parametrize("ids", PORTED, ids=lambda ids: ids[0])
def test_each_ported_workflow_has_its_proof(ids: tuple[str, ...]) -> None:
    assert PORTED[ids]
    for proof in PORTED[ids]:
        module, _, names = proof.partition(":")
        missing = {name.strip() for name in names.split(",")} - _tests_in(module)
        assert not missing, (ids, module, missing)


def test_the_rows_match_the_migration_plan() -> None:
    if not PLAN_DOC.is_file():
        pytest.skip(f"{PLAN_DOC} is not checked out (gitignored plan directory)")
    rows = set()
    for line in PLAN_DOC.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 3 and "PORT" in cells[2]:
            rows.add(tuple(re.findall(r"`([A-Za-z0-9_-]{12,})`", cells[0])))
    assert rows == set(PORTED)
