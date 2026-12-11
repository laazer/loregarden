"""Lightweight, version-tracked SQLite migrations.

Replaces the previous ad-hoc chain of ``PRAGMA table_info`` + ``ALTER TABLE``
calls with an ordered registry recorded in a ``schema_migrations`` table. Each
migration still guards its own changes (so it is safe to run against databases
at any prior point in history, including brand-new ones created by
``SQLModel.metadata.create_all``), but now the applied set is tracked, ordered,
and auditable — and future non-idempotent migrations can rely on run-once
semantics.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from loregarden.db import versions
from loregarden.db.migration_ids import assert_migration_ids_are_sound
from loregarden.db.migration_registry import (
    Migration,
    SiblingOrder,
    chain_order,
    import_submodules,
)
from loregarden.db.migrations_agent_grants import m_agent_tool_grants
from loregarden.db.migrations_agentless_gates import m_agentless_stage_exit_actions
from loregarden.db.migrations_backend_lane import m_blobert_backend_lane
from loregarden.db.migrations_block_kind_prompts import m_block_kind_in_role_prompts
from loregarden.db.migrations_block_kinds import m_ticket_block_kind
from loregarden.db.migrations_block_repair import m_auto_repair_columns
from loregarden.db.migrations_blocked_run_reason import m_blocked_run_reason
from loregarden.db.migrations_btw import (
    m_btw_exchange_deleted_at,
    m_btw_exchanges,
)
from loregarden.db.migrations_chat import (
    m_baxter_chat_runtime,
    m_baxter_chat_tables,
    m_chat_message_attachments,
    m_chat_message_parts,
    m_chat_session_worktrees,
    m_chat_turn_answer,
    m_chat_turn_thinking,
)
from loregarden.db.migrations_composer import m_composer_commands
from loregarden.db.migrations_design_plan_gate import (
    m_approve_design_plans_columns,
    m_design_plan_gates,
)
from loregarden.db.migrations_diff_comments import (
    m_branch_diff_comments,
    m_ticket_diff_comments,
)
from loregarden.db.migrations_docker import m_docker_capacity_ledger
from loregarden.db.migrations_docker_polling import m_docker_lease_polling
from loregarden.db.migrations_doctor import (
    m_agent_run_lease,
    m_agent_run_preflight,
    m_agent_run_process_identity,
    m_agent_slot_number_unique,
    m_orchestration_run_lease,
    m_stage_park_approvals,
)
from loregarden.db.migrations_exit_actions import m_runtime_exit_actions
from loregarden.db.migrations_external_harness import m_external_harness_columns
from loregarden.db.migrations_fk_repair import m_repair_dangling_references
from loregarden.db.migrations_frozen_runs import (
    m_agent_run_auto_approve,
    m_agent_run_changed_paths,
    m_agent_run_handoff_liveness,
    m_agent_run_orchestration_id,
    m_agent_run_timeout_override,
    m_approval_auto_resolution_audit,
    m_approval_checklist,
    m_approval_columns,
    m_artifact_evidence,
    m_branch_triage_message_run,
    m_branch_triage_message_status,
    m_branch_triage_messages,
    m_orchestration_idempotency_key,
    m_orchestration_run_columns,
    m_queued_run_created_at,
    m_queued_run_failure_columns,
    m_run_approval_event_enum_values,
    m_run_cancel_requested,
    m_run_log_lines_table,
    m_run_messages_table,
    m_triage_message_run_id,
    m_triage_messages_table,
    m_workspace_scoped_runs_and_approvals,
)
from loregarden.db.migrations_frozen_tickets import (
    m_agent_model_columns,
    m_clear_classify_next_agent_backfill,
    m_compatibility_posture,
    m_definition_versioning,
    m_git_automation,
    m_ticket_columns,
    m_ticket_dependencies_table,
    m_ticket_enum_values,
    m_ticket_integration_review,
    m_ticket_relations_table,
    m_ticket_scope_reroute_agent,
    m_ticket_tags,
    m_workspace_codex_model,
    m_workspace_effort_columns,
    m_workspace_opencode_columns,
    m_workspace_runtime_columns,
    m_workspace_workflow_override,
    m_worktree_ticket_id,
)
from loregarden.db.migrations_git_boundary import (
    m_agent_run_boundary_verdict,
    m_agent_run_git_boundary,
)
from loregarden.db.migrations_github_issues import (
    m_github_issue_links,
    m_github_push_on_edit,
    m_github_sync_settings,
)
from loregarden.db.migrations_handoffs import m_backfill_handoff_artifacts
from loregarden.db.migrations_human_verification import m_human_verification_brief
from loregarden.db.migrations_initiative_ids import m_initiative_number_pool
from loregarden.db.migrations_instances import m_instance_templates
from loregarden.db.migrations_landing import m_ticket_landing_columns
from loregarden.db.migrations_learning_applications import (
    m_learning_applications_table,
    m_memory_health_snapshots_table,
)
from loregarden.db.migrations_ledger import m_retire_unmerged_branch_ledger_ids
from loregarden.db.migrations_lmstudio_iterations import m_lmstudio_max_iterations
from loregarden.db.migrations_mcp import (
    m_mcp_server_health,
    m_mcp_server_rate_limit,
    m_mcp_server_tool_catalog,
    m_mcp_server_tool_policy,
    m_mcp_servers_table,
    m_mcp_tool_calls_table,
)
from loregarden.db.migrations_memory_briefings import m_memory_briefings_table
from loregarden.db.migrations_queue import (
    m_agent_run_prompt_chars,
    m_agent_run_read_paths,
    m_agent_run_status_index,
    m_changed_paths_recorded_at,
    m_domain_event_indexes,
    m_global_agent_slots,
    m_lane_entry_dismissed,
    m_lane_entry_force,
    m_lane_entry_kind,
    m_lane_entry_run_options,
    m_lane_repair_hold,
    m_orchestration_monitor_mode,
    m_orchestration_timeout_override,
    m_per_slot_queues,
)
from loregarden.db.migrations_reference import m_reference_pages_table
from loregarden.db.migrations_retry_block import m_backfill_stage_retry_block
from loregarden.db.migrations_rework_kind import m_rework_feedback_kind
from loregarden.db.migrations_run_usage import m_agent_run_token_usage
from loregarden.db.migrations_run_usage_status import m_run_usage_status
from loregarden.db.migrations_skills import m_skill_versioning
from loregarden.db.migrations_stage_fanout import m_stage_fanout_groups
from loregarden.db.migrations_stage_keys import m_canonical_stage_keys
from loregarden.db.migrations_templates import (
    m_adversarial_planning,
    m_agent_is_default_stages,
    m_alternative_impl_group,
    m_clear_phantom_skill_names,
    m_ensure_terminal_stage,
    m_extended_tdd_reject_route,
    m_light_heavy_rigor_triage,
    m_parallel_review_in_v3,
    m_plan_skill_on_plan_stage,
    m_playtest_scene_placeholder,
    m_refactor_skill_routes,
    m_repin_terminal_less_instances,
    m_repin_unregistered_skill_instances,
    m_require_implement_real_surface,
    m_require_verify_evidence,
    m_retire_agent_owned_gate_items,
    m_verify_stage_in_v3,
)
from loregarden.db.migrations_ticket_criteria_checks import m_ticket_criteria_checked
from loregarden.db.migrations_ticket_ids import (
    m_structured_ticket_ids,
    m_unique_ticket_number,
)
from loregarden.db.migrations_ticket_studio import (
    m_reference_repos,
    m_ticket_studio_preview_state,
    m_ticket_studio_tables,
    m_ticket_studio_turn_lifecycle,
)
from loregarden.db.migrations_ticket_workspace import m_tickets_workspace_binding
from loregarden.db.migrations_ux_coverage import m_ux_design_everywhere
from loregarden.db.migrations_ux_lanes import m_ux_lanes_in_v3
from loregarden.db.migrations_ux_purpose import m_ux_purpose_in_design_lanes
from loregarden.db.migrations_verdict_channel import m_verdict_channel
from loregarden.db.migrations_views import (
    m_sidebar_entry_pinned,
    m_view_store,
    m_view_viewport,
)
from loregarden.db.migrations_workspace_archive import m_workspace_archived_at
from sqlalchemy.engine import Engine

#: Closed: every id here has shipped, and `SHIPPED_MIGRATION_IDS` mirrors it. New
#: migrations go in `db/versions/`, one per module — see `migration_registry`.
FROZEN_MIGRATIONS: list[tuple[str, Migration]] = [
    ("0001_workspace_workflow_override", m_workspace_workflow_override),
    ("0002_ticket_columns", m_ticket_columns),
    ("0003_workspace_runtime_columns", m_workspace_runtime_columns),
    ("0004_approval_columns", m_approval_columns),
    ("0005_agent_run_orchestration_id", m_agent_run_orchestration_id),
    ("0006_orchestration_run_columns", m_orchestration_run_columns),
    ("0007_triage_messages_table", m_triage_messages_table),
    ("0008_ticket_studio_tables", m_ticket_studio_tables),
    ("0009_ticket_diff_comments", m_ticket_diff_comments),
    ("0010_branch_diff_comments", m_branch_diff_comments),
    ("0011_branch_triage_messages", m_branch_triage_messages),
    ("0012_agent_run_auto_approve", m_agent_run_auto_approve),
    ("0013_ticket_studio_preview_state", m_ticket_studio_preview_state),
    ("0014_queued_run_failure_columns", m_queued_run_failure_columns),
    ("0015_agent_model_columns", m_agent_model_columns),
    ("0016_triage_message_run_id", m_triage_message_run_id),
    ("0017_agent_run_timeout_override", m_agent_run_timeout_override),
    ("0018_approval_checklist", m_approval_checklist),
    ("0019_clear_classify_next_agent_backfill", m_clear_classify_next_agent_backfill),
    ("0020_compatibility_posture", m_compatibility_posture),
    ("0021_branch_triage_message_status", m_branch_triage_message_status),
    ("0022_definition_versioning", m_definition_versioning),
    ("0023_light_heavy_rigor_triage", m_light_heavy_rigor_triage),
    ("0024_agent_run_changed_paths", m_agent_run_changed_paths),
    ("0025_artifact_evidence", m_artifact_evidence),
    ("0026_verify_stage_in_v3", m_verify_stage_in_v3),
    ("0027_parallel_review_in_v3", m_parallel_review_in_v3),
    ("0028_require_verify_evidence", m_require_verify_evidence),
    ("0029_require_implement_real_surface", m_require_implement_real_surface),
    ("0030_refactor_skill_routes", m_refactor_skill_routes),
    ("0031_plan_skill_on_plan_stage", m_plan_skill_on_plan_stage),
    ("0032_adversarial_planning", m_adversarial_planning),
    ("0033_run_messages_table", m_run_messages_table),
    ("0034_mcp_servers_table", m_mcp_servers_table),
    ("0035_mcp_server_tool_policy", m_mcp_server_tool_policy),
    ("0036_mcp_tool_calls_table", m_mcp_tool_calls_table),
    ("0037_mcp_server_health", m_mcp_server_health),
    ("0038_mcp_server_rate_limit", m_mcp_server_rate_limit),
    ("0039_queued_run_created_at", m_queued_run_created_at),
    ("0040_approval_auto_resolution_audit", m_approval_auto_resolution_audit),
    ("0041_agent_run_handoff_liveness", m_agent_run_handoff_liveness),
    ("0042_ticket_enum_values", m_ticket_enum_values),
    ("0043_run_approval_event_enum_values", m_run_approval_event_enum_values),
    ("0044_ticket_scope_reroute_agent", m_ticket_scope_reroute_agent),
    ("0045_ensure_terminal_stage", m_ensure_terminal_stage),
    ("0046_ticket_integration_review", m_ticket_integration_review),
    ("0047_ticket_dependencies_table", m_ticket_dependencies_table),
    ("0048_chat_message_parts", m_chat_message_parts),
    ("0049_run_cancel_requested", m_run_cancel_requested),
    ("0050_baxter_chat_tables", m_baxter_chat_tables),
    ("0051_ticket_studio_turn_lifecycle", m_ticket_studio_turn_lifecycle),
    ("0052_git_automation", m_git_automation),
    ("0053_workspace_effort_columns", m_workspace_effort_columns),
    ("0054_workspace_scoped_runs_and_approvals", m_workspace_scoped_runs_and_approvals),
    ("0055_branch_triage_message_run", m_branch_triage_message_run),
    ("0056_reference_repos", m_reference_repos),
    ("0057_mcp_server_tool_catalog", m_mcp_server_tool_catalog),
    ("0058_global_agent_slots", m_global_agent_slots),
    ("0059_per_slot_queues", m_per_slot_queues),
    ("0060_chat_turn_thinking", m_chat_turn_thinking),
    ("0061_chat_turn_answer", m_chat_turn_answer),
    ("0062_lane_entry_kind", m_lane_entry_kind),
    ("0063_btw_exchanges", m_btw_exchanges),
    ("0064_lane_entry_run_options", m_lane_entry_run_options),
    ("0065_workspace_codex_model", m_workspace_codex_model),
    ("0066_baxter_chat_runtime", m_baxter_chat_runtime),
    ("0067_orchestration_timeout_override", m_orchestration_timeout_override),
    ("0068_clear_phantom_skill_names", m_clear_phantom_skill_names),
    ("0069_skill_versioning", m_skill_versioning),
    ("0070_stage_fanout_groups", m_stage_fanout_groups),
    ("0071_backfill_handoff_artifacts", m_backfill_handoff_artifacts),
    ("0072_ticket_tags", m_ticket_tags),
    ("0073_ticket_relations", m_ticket_relations_table),
    ("0074_lane_entry_dismissed", m_lane_entry_dismissed),
    ("0075_composer_commands", m_composer_commands),
    ("0076_worktree_ticket_id", m_worktree_ticket_id),
    ("0077_workspace_opencode_columns", m_workspace_opencode_columns),
    ("0078_external_harness_columns", m_external_harness_columns),
    ("0079_agent_run_git_boundary", m_agent_run_git_boundary),
    ("0080_agent_run_boundary_verdict", m_agent_run_boundary_verdict),
    ("0081_agent_run_preflight", m_agent_run_preflight),
    ("0082_orchestration_run_lease", m_orchestration_run_lease),
    ("0083_agent_slot_number_unique", m_agent_slot_number_unique),
    ("0084_repair_dangling_references", m_repair_dangling_references),
    ("0086_agent_run_lease", m_agent_run_lease),
    ("0087_view_store", m_view_store),
    ("0088_playtest_scene_placeholder", m_playtest_scene_placeholder),
    ("0089_retire_agent_owned_gate_items", m_retire_agent_owned_gate_items),
    ("0090_agent_run_process_identity", m_agent_run_process_identity),
    ("0091_sidebar_entry_pinned", m_sidebar_entry_pinned),
    ("0092_structured_ticket_ids", m_structured_ticket_ids),
    ("0093_repin_terminal_less_instances", m_repin_terminal_less_instances),
    ("0094_repin_unregistered_skill_instances", m_repin_unregistered_skill_instances),
    ("0095_reference_pages_table", m_reference_pages_table),
    ("0096_agent_run_token_usage", m_agent_run_token_usage),
    ("0097_unique_ticket_number", m_unique_ticket_number),
    # 0096 through 0099 were claimed concurrently on four branches. They merge
    # in numeric order, which is what the append-only prefix assertion checks —
    # the numbers were never in doubt, only which branch landed first.
    ("0098_view_viewport", m_view_viewport),
    ("0099_memory_briefings_table", m_memory_briefings_table),
    ("0100_agent_tool_grants", m_agent_tool_grants),
    ("0101_lane_entry_force", m_lane_entry_force),
    ("0102_backfill_stage_retry_block", m_backfill_stage_retry_block),
    ("0103_rework_feedback_kind", m_rework_feedback_kind),
    ("0104_lmstudio_max_iterations", m_lmstudio_max_iterations),
    ("0105_run_usage_status", m_run_usage_status),
    ("0106_blocked_run_reason", m_blocked_run_reason),
    ("0107_verdict_channel", m_verdict_channel),
    ("0108_alternative_impl_group", m_alternative_impl_group),
    ("0109_orchestration_monitor_mode", m_orchestration_monitor_mode),
    ("0110_domain_event_indexes", m_domain_event_indexes),
    ("0111_agent_run_prompt_chars", m_agent_run_prompt_chars),
    ("0112_agent_is_default_stages", m_agent_is_default_stages),
    ("0113_changed_paths_recorded_at", m_changed_paths_recorded_at),
    ("0114_canonical_stage_keys", m_canonical_stage_keys),
    ("0115_agent_run_read_paths", m_agent_run_read_paths),
    ("0116_human_verification_brief", m_human_verification_brief),
    ("0117_lane_repair_hold", m_lane_repair_hold),
    ("0118_run_log_lines_table", m_run_log_lines_table),
    ("0119_orchestration_idempotency_key", m_orchestration_idempotency_key),
    # Renumbered twice while this branch was open: 0117, then 0118, were both
    # claimed by migrations that reached main first. Identity is the id string
    # and the list is append-only, so a branch that has not landed takes the
    # next free number rather than contesting one — which is exactly what the
    # ledger in `migration_ids` is for.
    ("0120_docker_capacity_ledger", m_docker_capacity_ledger),
    ("0121_docker_lease_polling", m_docker_lease_polling),
    ("0122_btw_exchange_deleted_at", m_btw_exchange_deleted_at),
    ("0123_ux_lanes_in_v3", m_ux_lanes_in_v3),
    ("0124_ux_design_everywhere", m_ux_design_everywhere),
    ("0125_extended_tdd_reject_route", m_extended_tdd_reject_route),
    ("0126_stage_park_approvals", m_stage_park_approvals),
    ("0127_agent_run_status_index", m_agent_run_status_index),
    ("0128_chat_session_worktrees", m_chat_session_worktrees),
    ("0129_blobert_backend_lane", m_blobert_backend_lane),
    ("0130_retire_unmerged_branch_ledger_ids", m_retire_unmerged_branch_ledger_ids),
    ("0131_tickets_workspace_binding", m_tickets_workspace_binding),
    ("0132_approve_design_plans_columns", m_approve_design_plans_columns),
    ("0133_design_plan_gates", m_design_plan_gates),
    ("0134_initiative_number_pool", m_initiative_number_pool),
    ("0135_ticket_block_kind", m_ticket_block_kind),
    ("0136_auto_repair_columns", m_auto_repair_columns),
    ("0137_block_kind_in_role_prompts", m_block_kind_in_role_prompts),
    # Re-run: the first pass counted the automated reconciler as a human editor.
    # 0139, not 0138: 0138 is `0138_runtime_exit_actions`, registered at the end.
    ("0139_block_kind_in_role_prompts_again", m_block_kind_in_role_prompts),
    ("0140_ticket_landing_columns", m_ticket_landing_columns),
    ("0141_learning_applications_table", m_learning_applications_table),
    ("0142_memory_health_snapshots_table", m_memory_health_snapshots_table),
    ("0143_github_issue_links", m_github_issue_links),
    ("0144_github_sync_settings", m_github_sync_settings),
    ("0145_github_push_on_edit", m_github_push_on_edit),
    ("0146_instance_templates", m_instance_templates),
    ("0147_ux_purpose_in_design_lanes", m_ux_purpose_in_design_lanes),
    ("0148_chat_message_attachments", m_chat_message_attachments),
    # Out of numeric order on purpose, and the id must never change: the live
    # database applied 0138 from the branch that wrote it on 2026-09-16, before
    # main had 0139..0148, so a renumbered id would run it a second time. On a
    # fresh database it now runs after 0147 — which only edits a stage brief —
    # and rewrites every `gate_required` the older migrations above wrote.
    ("0138_runtime_exit_actions", m_runtime_exit_actions),
    ("0149_agentless_stage_exit_actions", m_agentless_stage_exit_actions),
    ("0150_workspace_archived_at", m_workspace_archived_at),
    ("0151_ticket_criteria_checked", m_ticket_criteria_checked),
]

import_submodules(versions)
#: The versioned migrations, ordered by their `after` links below the frozen tail.
#: Forks are allowed; `test_migration_forks_commute` proves each one commutes.
VERSION_CHAIN = chain_order(FROZEN_MIGRATIONS[-1][0], versions.REGISTRY.registered())


def ordered_migrations(siblings: SiblingOrder) -> list[tuple[str, Migration]]:
    """Everything this build applies, with each fork's siblings in ``siblings`` order."""
    chain = chain_order(FROZEN_MIGRATIONS[-1][0], versions.REGISTRY.registered(), siblings=siblings)
    return [*FROZEN_MIGRATIONS, *((item.id, item.migrate) for item in chain.ordered)]


#: Everything this build applies, in order.
MIGRATIONS: list[tuple[str, Migration]] = ordered_migrations(SiblingOrder.BY_ID)

assert_migration_ids_are_sound([migration_id for migration_id, _ in MIGRATIONS])

from loregarden.db.migrations_runner import (  # noqa: E402
    apply_pending,
    pending_migration_ids,
)
from loregarden.db.shared_database_guard import (  # noqa: E402
    assert_may_change_shared_schema,
    assert_may_migrate,
)

#: The checkout this registry was loaded from — `server/loregarden/db/` is three
#: levels below it.
_CODE_ROOT = Path(__file__).resolve().parents[3]


def assert_may_change_schema(engine: Engine, tables: Iterable[str]) -> None:
    """Refuse a worktree build's change to the shared schema before `init_db` writes anything."""
    assert_may_change_shared_schema(
        engine, tables, [mid for mid, _ in MIGRATIONS], code_root=_CODE_ROOT
    )


def apply_migrations(engine: Engine) -> list[str]:
    """Apply every pending migration in this registry, in order.

    Refuses first when this is a worktree build about to migrate the shared
    database ahead of main — see `shared_database_guard`.
    """
    database = Path(engine.url.database) if engine.url.database else None
    pending = pending_migration_ids(engine, [mid for mid, _ in MIGRATIONS])
    assert_may_migrate(database, pending, code_root=_CODE_ROOT)
    return apply_pending(engine, MIGRATIONS)


__all__ = ["MIGRATIONS", "apply_migrations", "assert_may_change_schema"]
