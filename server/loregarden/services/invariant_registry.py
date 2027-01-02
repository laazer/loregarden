"""Every state invariant the reconciler enforces: the one list, `INVARIANTS`.

Adding a fix for a bad state? Register it here (`services.invariants` says
why): a detector, a repair, and either the test that proves the guard
(`DEFECT`) or the reason the state is entered legitimately (`EXPECTED`).
`test_invariants.py` fails a registration missing any of them, and the reconcile
pass picks it up from `INVARIANTS` by name (`reconciliation.PERIODIC_STEPS`).

Each `Invariant(...)` is defined beside the detector it names, or in its
family's module (`block_invariants`, `landing_invariants`, `workflow_invariants`,
`dependency_invariants`, `queue_invariants`, `scope_invariants`, ...), and
imported here as an upper-case constant. Registering one is adding it to
`INVARIANTS`; `pr_fix_coverage_check` reads the names through those imports.
"""

from __future__ import annotations

from loregarden.services.answered_question_blocks import ANSWERS_OUTRANK_THE_ASKING_RUN
from loregarden.services.block_cause import BLOCK_REASONS_NAME_A_CAUSE
from loregarden.services.block_invariants import (
    CAPACITY_BLOCKS_RESUME,
    CAPACITY_WAITS_ARE_NOT_WORK,
    EVERY_BLOCK_IS_SETTLED,
    EXHAUSTED_GATES_BLOCK,
    NO_TICKET_IS_BLOCKED_BY_A_LIVE_RUN,
    NO_TICKET_IS_STRANDED_BY_A_REFUSED_OVERLAP_WAIT,
    UNAVAILABLE_GATES_ARE_NOT_WORK,
)
from loregarden.services.block_text_invariant import BLOCK_REASONS_CARRY_NO_TERMINAL_CODES
from loregarden.services.capacity_wait_invariants import CAPACITY_WAITERS_HOLD_NO_LANE
from loregarden.services.chat_cancel_invariant import (
    CHAT_TURNS_CANCELLED_WHILE_QUEUED_STAY_UNSTARTED,
)
from loregarden.services.chat_stop_invariant import STOPPED_TRIAGE_TURNS_KEEP_THE_STOP
from loregarden.services.chat_turn_liveness_invariant import (
    PENDING_CHAT_TURNS_NAME_A_LIVE_AGENT,
)
from loregarden.services.chat_wait_invariant import OUTSTANDING_CHAT_WAITS_NAME_A_LIVE_CHILD
from loregarden.services.cleared_piece_evidence import CLEARED_PIECES_NAME_ADMITTED_EVIDENCE
from loregarden.services.closed_ticket_answers import CLOSED_TICKETS_TAKE_NO_ANSWERS
from loregarden.services.closed_ticket_cards import (
    CLOSED_TICKETS_HOLD_NO_PENDING_CARDS,
    CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS,
)
from loregarden.services.closed_ticket_orchestrations import (
    ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET,
)
from loregarden.services.codex_pin_invariant import NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL
from loregarden.services.decision_fold_invariant import QUESTIONS_AND_DECISIONS_ARE_ONE_ITEM
from loregarden.services.dependency_invariants import (
    HELD_TICKETS_RESUME,
    NO_TICKET_DEPENDS_ON_AN_ANCESTOR,
    NO_WAIT_LOOP_THROUGH_A_PARENT,
)
from loregarden.services.diff_artifact_repair import DIFFS_SHOW_NO_DELETED_FILE_HEADER
from loregarden.services.document_anchors.anchor_counts import (
    ANCHOR_COUNTS_MATCH_THEIR_ANCHOR_ROWS,
)
from loregarden.services.done_ticket_blocks import (
    DONE_TICKETS_CARRY_NO_BLOCK,
    WONT_DO_TICKETS_CARRY_NO_BLOCK,
)
from loregarden.services.duplicate_push_invariant import (
    NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES,
)
from loregarden.services.empty_staging_invariant import (
    NO_LIVE_ENTRY_STAGES_AN_EMPTY_DIFF,
)
from loregarden.services.external_run_boundary import EXTERNAL_RUNS_RECORD_THEIR_START
from loregarden.services.fanout_attempt_invariant import (
    FANOUT_ATTEMPTS_END_WITH_THEIR_RUN,
    SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE,
)
from loregarden.services.fix_coverage_pointer_invariant import (
    FIX_COVERAGE_POINTERS_RESOLVE,
)
from loregarden.services.friction.orphans import FRICTION_LOOPS_KEEP_THEIR_EVIDENCE
from loregarden.services.ghost_waiter_invariant import (
    WAITING_LEASES_NAME_A_LIVE_LAUNCHER,
)
from loregarden.services.handoff_deferral_invariant import (
    HANDOFFS_DEFER_NO_REQUIRED_ITEM,
    HANDOFFS_LEAVE_NO_REQUIRED_ITEM_UNFINISHED,
)
from loregarden.services.idle_run_invariant import IDLE_TICKETS_ARE_HELD
from loregarden.services.in_server_lease_invariant import IN_SERVER_HOLDS_RENEW_OR_END
from loregarden.services.invariants import Invariant
from loregarden.services.land_verification_invariant import (
    LAND_VERIFICATION_RAN,
)
from loregarden.services.land_verification_receipt_writer import (
    LAND_VERIFICATION_RECEIPT_IS_SERVICE_WRITTEN,
)
from loregarden.services.land_verify_checkout_invariant import (
    ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED,
)
from loregarden.services.landing_backup import LANDINGS_REACH_A_REMOTE
from loregarden.services.landing_claim_reentry import QUEUED_LANDINGS_HOLD_THEIR_CLAIM
from loregarden.services.landing_invariants import (
    DELIVERIES_OUTSIDE_THE_PIPELINE_ARE_RECORDED,
    DONE_TICKET_SHIP_IS_OBSERVABLE,
    HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED,
    LANDED_WORK_IS_COMMITTED,
    LANDED_WORK_REACHES_THE_BASE,
    LANDING_BLOCKS_CLEAR,
    LANDINGS_CARRY_THE_WORK,
    LANDINGS_SURVIVE_THEIR_BRANCH,
    PARENTS_CLOSE_WITH_THEIR_OWN_WORK,
    PUBLISH_CARDS_CLOSE,
    REFUSED_LANDINGS_WAIT_FOR_A_CHANGE,
    TICKET_BRANCHES_HOLD_HISTORY,
)
from loregarden.services.landing_repair_invariant import FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN
from loregarden.services.launch_length_invariant import NO_TICKET_IS_BLOCKED_BY_A_REFUSED_LAUNCH
from loregarden.services.learning_ledger_invariants import (
    BRIEFINGS_COUNT_WHAT_THEY_DELIVERED,
    CONCLUDED_RUNS_GRADE_THEIR_LEARNINGS,
)
from loregarden.services.merge_queue_behind import QUEUED_ENTRIES_NAME_THE_CURRENT_HEAD
from loregarden.services.merge_queue_closed_prs import STOPPED_ENTRIES_OUTLIVE_NO_CLOSED_PR
from loregarden.services.merge_queue_stale_cards import STOPPED_CARDS_CLOSE_WHEN_QUEUED_AGAIN
from loregarden.services.merge_queue_trailer_invariant import (
    MERGE_QUEUE_SQUASH_NAMES_ITS_TICKET,
)
from loregarden.services.merge_turn_usage_record import (
    INTEGRATION_MERGE_RUNS_RECORD_THEIR_USAGE,
)
from loregarden.services.orchestration_stage_invariant import ORCHESTRATIONS_NAME_THEIR_STAGE
from loregarden.services.orphaned_orchestrations import ORCHESTRATIONS_OUTLIVE_NO_DRIVER
from loregarden.services.overlap_holds import OVERLAP_WAITS_STAND_ON_A_SHARED_FILE
from loregarden.services.overlap_order_invariant import NO_DIFF_TICKETS_WAIT_ON_NO_PLANNED_OVERLAP
from loregarden.services.oversized_ticket_census import (
    TICKETS_ARE_CREATED_UNDER_THE_SIZE_CAPS,
)
from loregarden.services.parent_gate_dispatch import PARENTS_RUN_THEIR_OWED_GATE
from loregarden.services.parked_gate_sign_off import PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS
from loregarden.services.pre_spawn_failure_invariant import (
    BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND,
    PRE_SPAWN_FAILURES_ARE_NOT_WORK,
)
from loregarden.services.proven_evidence_ledger import PROVEN_EVIDENCE_IS_NOT_HELD_OPEN
from loregarden.services.provider_refusal_invariant import PROVIDER_REFUSALS_ARE_MARKED
from loregarden.services.queue_invariants import (
    DEAD_ORCHESTRATION_OCCUPANTS_DO_NOT_HOLD_LANES,
    ESCALATED_BLOCKS_HOLD_NO_LANE,
    EVERY_BUSY_LANE_HAS_AN_OCCUPANT,
    HELD_REPAIRS_READ_IN_PROGRESS,
    ONE_WAITING_ENTRY_PER_TICKET,
    SETTLED_HOLDS_READ_BLOCKED,
    WAITING_ENTRIES_HAVE_NO_LIVE_WORK,
)
from loregarden.services.queued_override_invariant import QUEUED_OVERRIDES_APPLY
from loregarden.services.reference_survey.invariants import (
    FINISHED_PASSES_CLOSE_THEIR_CARRIER,
    SOURCES_HOLD_NO_FIRST_IN_LINE_PRIORITY,
    SURVEY_CARDS_CLOSE,
    SURVEY_MAPS_SPLIT_WHAT_NO_PASS_CAN_HOLD,
)
from loregarden.services.rejected_gate_invariant import REJECTED_GATES_WAIT_ON_A_PERSON
from loregarden.services.reload_sentinel_invariant import RELOAD_SENTINEL_STAYS_IN_LOREGARDEN
from loregarden.services.repair_pass_blocks import (
    NO_BLOCK_OUTLIVES_A_PASSING_REPAIR,
)
from loregarden.services.replaced_plan import NO_TICKET_IS_HELD_BY_A_REPLACED_PLAN
from loregarden.services.requeued_block_decisions import REQUEUED_BLOCKS_LEAVE_NO_DECISION_CARD
from loregarden.services.rework_cap_checks import REWORK_PAUSES_STAND_ON_CHARGED_ROUNDS
from loregarden.services.run_digest_store import ENDED_RUNS_HAVE_A_DIGEST
from loregarden.services.runs.run_ending_invariants import (
    FINAL_RUNS_RECORD_THEIR_COMPLETION,
    RUN_PARENTS_END_WITH_THEIR_RUN,
    RUNS_COMPLETE_ONCE,
    RUNS_END_THROUGH_THEIR_COMPLETION,
)
from loregarden.services.runs.run_failure_invariant import FAILED_RUNS_HAVE_A_FAILURE_KIND
from loregarden.services.runs.run_output_sweep import SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES
from loregarden.services.runs.run_usage_invariant import TERMINAL_RUNS_HAVE_A_USAGE_STATUS
from loregarden.services.scope_invariants import (
    DONE_TICKETS_HAVE_SETTLED_CRITERIA,
    FINDINGS_OUTLIVE_THEIR_SOURCE,
    FOLLOW_UPS_LEAVE_THEIR_SOURCE,
    RUN_FILINGS_ARE_FINDINGS,
    UNDECIDED_FINDINGS_DO_NOT_RUN,
    UNRESOLVED_OPEN_SHRINK_IS_AUDITED,
)
from loregarden.services.scratch_space_invariant import SCRATCH_VOLUMES_HOLD_A_SUITE
from loregarden.services.staged_removal_blocks import (
    NO_COMMIT_IS_REFUSED_FOR_A_PATH_GIT_CANNOT_MATCH,
)
from loregarden.services.stale_stage_card_invariant import STALE_STAGE_CARDS_ARE_CLOSED
from loregarden.services.start_key_invariants import (
    PARKED_STARTS_KEEP_THEIR_KEY,
    UNSTARTED_RUNS_HOLD_NO_START_KEY,
)
from loregarden.services.stopped_run_invariant import STOPPED_RUNS_DO_NOT_STAY_IN_FLIGHT
from loregarden.services.stranded_drives import FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES
from loregarden.services.stranded_resolver_pins import LANDING_RESOLVERS_HAVE_A_LOOP
from loregarden.services.stub_adapter_invariant import NO_WORKSPACE_RUNS_ON_AN_UNPINNED_STUB
from loregarden.services.superseded_decision_cards import SPENT_REPORTS_RAISE_NO_OPEN_DECISION
from loregarden.services.superseded_publish_invariant import (
    NO_LANDING_VERIFIES_A_TREE_THE_PUBLISH_REF_MOVED_PAST,
)
from loregarden.services.superseded_report_blocks import REQUEUES_SUPERSEDE_EARLIER_REPORTS
from loregarden.services.symbol_map.contents import UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED
from loregarden.services.symbol_map.idle_partitions import IDLE_SYMBOL_MAP_PARTITIONS_RETIRE
from loregarden.services.symbol_map.partitions import (
    NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING,
    ORPHANED_SYMBOL_MAP_PARTITION,
)
from loregarden.services.ticket_wait_invariant import PARKED_TICKETS_HAVE_AN_OPEN_WAIT
from loregarden.services.transcript_invariant import STORED_TRANSCRIPTS_ARE_BOUNDED
from loregarden.services.tree_merge_sweep import TREES_WAITING_FOR_A_MERGE_ARE_CARDED
from loregarden.services.ungated_stage_invariant import NO_STAGE_RUNS_PAST_AN_UNRUN_GATE
from loregarden.services.unjudged_gate_invariant import UNJUDGED_GATES_CLOSE
from loregarden.services.unpublished_push_invariant import (
    EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST,
)
from loregarden.services.unpublished_work_sweep import UNPUBLISHED_WORK_IS_CARDED
from loregarden.services.unrun_gate_resume import UNRUN_GATES_RETRY
from loregarden.services.usage_limit_invariant import USAGE_LIMIT_BLOCKS_ARE_PARKED
from loregarden.services.ux_answers_readability import LATEST_UX_ANSWERS_IS_READABLE
from loregarden.services.ux_answers_revisions import NEWEST_DESIGN_OUTPUT_IS_READ
from loregarden.services.waiting_approval_invariant import FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL
from loregarden.services.workflow_invariants import (
    AWAITING_STAGES_ARE_ASKED,
    CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS,
    RUNNING_STAGES_HAVE_A_LIVE_RUN,
    WAIVED_TICKETS_READ_WONT_DO,
)
from loregarden.services.workspace_hold_invariant import (
    NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO,
    SPENT_REVIEW_REROUTES_ON_A_MISSING_CAPTURE_RUNNER,
    WORKSPACE_HOLDS_NAME_A_LIVE_GAP,
)
from loregarden.services.workspace_repo_invariant import LIVE_WORKSPACES_HAVE_REAL_REPOS
from loregarden.services.workspace_slug_invariant import (
    WORKSPACE_SLUGS_ARE_BARE_PATH_SEGMENTS,
)
from loregarden.services.worktree_invariants import (
    ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT,
    CHAT_CHECKOUTS_KEEP_UP_WITH_THEIR_BASE,
    CHECKOUTS_FOLLOW_THEIR_BRANCH,
    CHECKOUTS_KEEP_THEIR_BRANCH,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_REGISTRATION,
    FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK,
    FINISHED_TICKETS_LEAVE_NO_LANDED_BRANCH,
    FINISHED_TICKETS_RELEASE_LANDED_TREES,
    RELEASES_LEAVE_NO_PARKED_CHECKOUT,
    WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH,
)

#: Ordered as `reconciliation.PERIODIC_STEPS` schedules them.
INVARIANTS: tuple[Invariant, ...] = (
    FRICTION_LOOPS_KEEP_THEIR_EVIDENCE,
    NO_COMMIT_IS_REFUSED_FOR_A_PATH_GIT_CANNOT_MATCH,
    NO_TICKET_IS_BLOCKED_BY_A_REFUSED_LAUNCH,
    CLOSED_TICKETS_TAKE_NO_ANSWERS,
    CLEARED_PIECES_NAME_ADMITTED_EVIDENCE,
    DIFFS_SHOW_NO_DELETED_FILE_HEADER,
    EXTERNAL_RUNS_RECORD_THEIR_START,
    QUEUED_OVERRIDES_APPLY,
    RUNNING_STAGES_HAVE_A_LIVE_RUN,
    EVERY_BUSY_LANE_HAS_AN_OCCUPANT,
    DEAD_ORCHESTRATION_OCCUPANTS_DO_NOT_HOLD_LANES,
    CAPACITY_WAITERS_HOLD_NO_LANE,
    WAITING_ENTRIES_HAVE_NO_LIVE_WORK,
    HELD_REPAIRS_READ_IN_PROGRESS,
    ONE_WAITING_ENTRY_PER_TICKET,
    SETTLED_HOLDS_READ_BLOCKED,
    ESCALATED_BLOCKS_HOLD_NO_LANE,
    EXHAUSTED_GATES_BLOCK,
    EVERY_BLOCK_IS_SETTLED,
    UNAVAILABLE_GATES_ARE_NOT_WORK,
    CAPACITY_WAITS_ARE_NOT_WORK,
    CAPACITY_BLOCKS_RESUME,
    UNRUN_GATES_RETRY,
    PARENTS_CLOSE_WITH_THEIR_OWN_WORK,
    PARENTS_RUN_THEIR_OWED_GATE,
    NO_WAIT_LOOP_THROUGH_A_PARENT,
    FOLLOW_UPS_LEAVE_THEIR_SOURCE,
    RUN_FILINGS_ARE_FINDINGS,
    LANDINGS_SURVIVE_THEIR_BRANCH,
    LANDING_RESOLVERS_HAVE_A_LOOP,
    FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN,
    NO_WORKSPACE_RUNS_ON_AN_UNPINNED_STUB,
    NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL,
    RELOAD_SENTINEL_STAYS_IN_LOREGARDEN,
    LANDING_BLOCKS_CLEAR,
    REFUSED_LANDINGS_WAIT_FOR_A_CHANGE,
    PUBLISH_CARDS_CLOSE,
    SURVEY_CARDS_CLOSE,
    FINISHED_PASSES_CLOSE_THEIR_CARRIER,
    SURVEY_MAPS_SPLIT_WHAT_NO_PASS_CAN_HOLD,
    SOURCES_HOLD_NO_FIRST_IN_LINE_PRIORITY,
    TICKET_BRANCHES_HOLD_HISTORY,
    LIVE_WORKSPACES_HAVE_REAL_REPOS,
    WORKSPACE_SLUGS_ARE_BARE_PATH_SEGMENTS,
    CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS,
    WAIVED_TICKETS_READ_WONT_DO,
    DONE_TICKETS_CARRY_NO_BLOCK,
    WONT_DO_TICKETS_CARRY_NO_BLOCK,
    BLOCK_REASONS_CARRY_NO_TERMINAL_CODES,
    BLOCK_REASONS_NAME_A_CAUSE,
    USAGE_LIMIT_BLOCKS_ARE_PARKED,
    PROVIDER_REFUSALS_ARE_MARKED,
    PARKED_TICKETS_HAVE_AN_OPEN_WAIT,
    REJECTED_GATES_WAIT_ON_A_PERSON,
    CLOSED_TICKETS_HOLD_NO_PENDING_CARDS,
    CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS,
    QUESTIONS_AND_DECISIONS_ARE_ONE_ITEM,
    AWAITING_STAGES_ARE_ASKED,
    ORCHESTRATIONS_OUTLIVE_NO_DRIVER,
    ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET,
    # After the orphan sweep, which settles a still-active run; this takes failed ones.
    FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES,
    HELD_TICKETS_RESUME,
    WORKSPACE_HOLDS_NAME_A_LIVE_GAP,
    SPENT_REVIEW_REROUTES_ON_A_MISSING_CAPTURE_RUNNER,
    NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO,
    HANDOFFS_DEFER_NO_REQUIRED_ITEM,
    HANDOFFS_LEAVE_NO_REQUIRED_ITEM_UNFINISHED,
    UNDECIDED_FINDINGS_DO_NOT_RUN,
    FINDINGS_OUTLIVE_THEIR_SOURCE,
    DONE_TICKETS_HAVE_SETTLED_CRITERIA,
    NO_TICKET_IS_BLOCKED_BY_A_LIVE_RUN,
    NO_TICKET_IS_STRANDED_BY_A_REFUSED_OVERLAP_WAIT,
    NO_TICKET_DEPENDS_ON_AN_ANCESTOR,
    NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES,
    NO_LANDING_VERIFIES_A_TREE_THE_PUBLISH_REF_MOVED_PAST,
    LANDED_WORK_IS_COMMITTED,
    LANDINGS_CARRY_THE_WORK,
    LAND_VERIFICATION_RAN,
    LAND_VERIFICATION_RECEIPT_IS_SERVICE_WRITTEN,
    ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED,
    ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT,
    WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH,
    RELEASES_LEAVE_NO_PARKED_CHECKOUT,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_REGISTRATION,
    FINISHED_TICKETS_RELEASE_LANDED_TREES,
    FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK,
    FINISHED_TICKETS_LEAVE_NO_LANDED_BRANCH,
    CHECKOUTS_KEEP_THEIR_BRANCH,
    CHECKOUTS_FOLLOW_THEIR_BRANCH,
    CHAT_CHECKOUTS_KEEP_UP_WITH_THEIR_BASE,
    UNRESOLVED_OPEN_SHRINK_IS_AUDITED,
    PROVEN_EVIDENCE_IS_NOT_HELD_OPEN,
    REWORK_PAUSES_STAND_ON_CHARGED_ROUNDS,
    DONE_TICKET_SHIP_IS_OBSERVABLE,
    RUN_PARENTS_END_WITH_THEIR_RUN,
    LANDED_WORK_REACHES_THE_BASE,
    HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED,
    TREES_WAITING_FOR_A_MERGE_ARE_CARDED,
    UNPUBLISHED_WORK_IS_CARDED,
    DELIVERIES_OUTSIDE_THE_PIPELINE_ARE_RECORDED,
    RUNS_COMPLETE_ONCE,
    RUNS_END_THROUGH_THEIR_COMPLETION,
    FINAL_RUNS_RECORD_THEIR_COMPLETION,
    FAILED_RUNS_HAVE_A_FAILURE_KIND,
    PRE_SPAWN_FAILURES_ARE_NOT_WORK,
    BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND,
    ORCHESTRATIONS_NAME_THEIR_STAGE,
    TERMINAL_RUNS_HAVE_A_USAGE_STATUS,
    STOPPED_RUNS_DO_NOT_STAY_IN_FLIGHT,
    STOPPED_TRIAGE_TURNS_KEEP_THE_STOP,
    OUTSTANDING_CHAT_WAITS_NAME_A_LIVE_CHILD,
    CHAT_TURNS_CANCELLED_WHILE_QUEUED_STAY_UNSTARTED,
    PENDING_CHAT_TURNS_NAME_A_LIVE_AGENT,
    SCRATCH_VOLUMES_HOLD_A_SUITE,
    WAITING_LEASES_NAME_A_LIVE_LAUNCHER,
    IN_SERVER_HOLDS_RENEW_OR_END,
    LANDINGS_REACH_A_REMOTE,
    QUEUED_LANDINGS_HOLD_THEIR_CLAIM,
    FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL,
    IDLE_TICKETS_ARE_HELD,
    STALE_STAGE_CARDS_ARE_CLOSED,
    # After the stale-card close, so a gate whose stage moved on is closed, not signed.
    PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS,
    REQUEUES_SUPERSEDE_EARLIER_REPORTS,
    SPENT_REPORTS_RAISE_NO_OPEN_DECISION,
    REQUEUED_BLOCKS_LEAVE_NO_DECISION_CARD,
    ANSWERS_OUTRANK_THE_ASKING_RUN,
    UNJUDGED_GATES_CLOSE,
    NO_STAGE_RUNS_PAST_AN_UNRUN_GATE,
    TICKETS_ARE_CREATED_UNDER_THE_SIZE_CAPS,
    STOPPED_ENTRIES_OUTLIVE_NO_CLOSED_PR,
    STOPPED_CARDS_CLOSE_WHEN_QUEUED_AGAIN,
    QUEUED_ENTRIES_NAME_THE_CURRENT_HEAD,
    MERGE_QUEUE_SQUASH_NAMES_ITS_TICKET,
    NO_LIVE_ENTRY_STAGES_AN_EMPTY_DIFF,
    ORPHANED_SYMBOL_MAP_PARTITION,
    NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING,
    CONCLUDED_RUNS_GRADE_THEIR_LEARNINGS,
    BRIEFINGS_COUNT_WHAT_THEY_DELIVERED,
    UNSTARTED_RUNS_HOLD_NO_START_KEY,
    PARKED_STARTS_KEEP_THEIR_KEY,
    INTEGRATION_MERGE_RUNS_RECORD_THEIR_USAGE,
    NO_DIFF_TICKETS_WAIT_ON_NO_PLANNED_OVERLAP,
    NO_TICKET_IS_HELD_BY_A_REPLACED_PLAN,
    OVERLAP_WAITS_STAND_ON_A_SHARED_FILE,
    IDLE_SYMBOL_MAP_PARTITIONS_RETIRE,
    SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES,
    STORED_TRANSCRIPTS_ARE_BOUNDED,
    ENDED_RUNS_HAVE_A_DIGEST,
    UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED,
    NEWEST_DESIGN_OUTPUT_IS_READ,
    LATEST_UX_ANSWERS_IS_READABLE,
    FANOUT_ATTEMPTS_END_WITH_THEIR_RUN,
    SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE,
    EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST,
    NO_BLOCK_OUTLIVES_A_PASSING_REPAIR,
    FIX_COVERAGE_POINTERS_RESOLVE,
    ANCHOR_COUNTS_MATCH_THEIR_ANCHOR_ROWS,
)
