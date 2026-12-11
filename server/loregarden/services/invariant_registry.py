"""Every state invariant the reconciler enforces, and the adapters that feed it.

Adding a fix for a bad state? Register it here (`services.invariants` says
why): a detector, a repair, and either the test that proves the guard
(`DEFECT`) or the reason the state is entered legitimately (`EXPECTED`).
`test_invariants.py` fails a registration missing any of them, and the reconcile
pass picks it up from `INVARIANTS` by name (`reconciliation.PERIODIC_STEPS`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, datetime, timezone

from loregarden.models.domain import (
    AgentSlot,
    InvariantReentry,
    Ticket,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.answered_question_blocks import ANSWERS_OUTRANK_THE_ASKING_RUN
from loregarden.services.block_cause import BLOCK_REASONS_NAME_A_CAUSE
from loregarden.services.block_settlement import settle_unclassified_blocks, unclassified_blocks
from loregarden.services.block_text_invariant import BLOCK_REASONS_CARRY_NO_TERMINAL_CODES
from loregarden.services.canary_guard import canary_run_for
from loregarden.services.capacity_block_resume import (
    cleared_capacity_violations,
    resume_cleared_capacity_blocks,
)
from loregarden.services.capacity_blocks import (
    capacity_block_violations,
    refile_capacity_violations,
)
from loregarden.services.cleared_piece_evidence import CLEARED_PIECES_NAME_ADMITTED_EVIDENCE
from loregarden.services.closed_sources import parents_closed_without_their_work
from loregarden.services.closed_ticket_answers import CLOSED_TICKETS_TAKE_NO_ANSWERS
from loregarden.services.closed_ticket_cards import (
    CLOSED_TICKETS_HOLD_NO_PENDING_CARDS,
    CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS,
)
from loregarden.services.closed_workflow_sweep import close_workflows, open_workflows
from loregarden.services.codex_pin_invariant import NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL
from loregarden.services.decision_fold_invariant import QUESTIONS_AND_DECISIONS_ARE_ONE_ITEM
from loregarden.services.dependency_release import releasable_tickets, release_tickets
from loregarden.services.diff_artifact_repair import DIFFS_SHOW_NO_DELETED_FILE_HEADER
from loregarden.services.done_ticket_blocks import (
    DONE_TICKETS_CARRY_NO_BLOCK,
    WONT_DO_TICKETS_CARRY_NO_BLOCK,
)
from loregarden.services.done_ticket_ship import (
    violations_for_invariant as _recorded_ship_violations,
)
from loregarden.services.external_run_boundary import EXTERNAL_RUNS_RECORD_THEIR_START
from loregarden.services.fanout_attempt_invariant import (
    FANOUT_ATTEMPTS_END_WITH_THEIR_RUN,
    SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE,
)
from loregarden.services.finding_placement_checks import (
    follow_ups_under_their_source,
    unrecorded_children_of_a_run,
)
from loregarden.services.gates.gate_parked_sweep import block_parked, parked_by_gate
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.handoff_deferral_invariant import HANDOFFS_DEFER_NO_REQUIRED_ITEM
from loregarden.services.idle_run_invariant import IDLE_TICKETS_ARE_HELD
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.land_verification_coverage import covered_landings
from loregarden.services.land_verification_receipt_writer import (
    LAND_VERIFICATION_RECEIPT_IS_SERVICE_WRITTEN,
)
from loregarden.services.landing_carried_work import done_tickets_that_landed_nothing
from loregarden.services.landing_refused import landings_retried_on_refused_tips
from loregarden.services.landing_repair_invariant import FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN
from loregarden.services.landing_survival_checks import landings_lost_from_their_branch
from loregarden.services.landing_uncommitted import uncommitted_at_landing
from loregarden.services.launch_length_invariant import NO_TICKET_IS_BLOCKED_BY_A_REFUSED_LAUNCH
from loregarden.services.learning_ledger_invariants import (
    BRIEFINGS_COUNT_WHAT_THEY_DELIVERED,
    CONCLUDED_RUNS_GRADE_THEIR_LEARNINGS,
)
from loregarden.services.live_run_refusal_blocks import tickets_blocked_by_a_live_run_refusal
from loregarden.services.merge_queue_behind import QUEUED_ENTRIES_NAME_THE_CURRENT_HEAD
from loregarden.services.merge_queue_closed_prs import STOPPED_ENTRIES_OUTLIVE_NO_CLOSED_PR
from loregarden.services.merge_queue_stale_cards import STOPPED_CARDS_CLOSE_WHEN_QUEUED_AGAIN
from loregarden.services.merge_turn_usage_record import (
    INTEGRATION_MERGE_RUNS_RECORD_THEIR_USAGE,
)
from loregarden.services.orchestration_stage_invariant import ORCHESTRATIONS_NAME_THEIR_STAGE
from loregarden.services.orphaned_orchestrations import ORCHESTRATIONS_OUTLIVE_NO_DRIVER
from loregarden.services.overlap_order_invariant import NO_DIFF_TICKETS_WAIT_ON_NO_PLANNED_OVERLAP
from loregarden.services.oversized_ticket_census import tickets_over_a_write_cap
from loregarden.services.parallel_queue import (
    last_lane_entry,
    record_ghost_reclaim,
    release_slot,
)
from loregarden.services.parent_gate_dispatch import PARENTS_RUN_THEIR_OWED_GATE
from loregarden.services.parked_gate_sign_off import PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS
from loregarden.services.parked_stage_resume import rerun_unasked_awaits, resume_stranded_stages
from loregarden.services.pre_spawn_failure_invariant import (
    BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND,
    PRE_SPAWN_FAILURES_ARE_NOT_WORK,
)
from loregarden.services.proven_evidence_ledger import PROVEN_EVIDENCE_IS_NOT_HELD_OPEN
from loregarden.services.queue_invariants import (
    ESCALATED_BLOCKS_HOLD_NO_LANE,
    HELD_REPAIRS_READ_IN_PROGRESS,
    SETTLED_HOLDS_READ_BLOCKED,
    WAITING_ENTRIES_HAVE_NO_LIVE_WORK,
)
from loregarden.services.queue_slot_claims import claim_is_fresh, slot_is_busy_with_nothing
from loregarden.services.queued_override_invariant import QUEUED_OVERRIDES_APPLY
from loregarden.services.reference_survey.invariants import (
    FINISHED_PASSES_CLOSE_THEIR_CARRIER,
    SOURCES_HOLD_NO_FIRST_IN_LINE_PRIORITY,
    SURVEY_CARDS_CLOSE,
    SURVEY_MAPS_SPLIT_WHAT_NO_PASS_CAN_HOLD,
)
from loregarden.services.reload_sentinel_invariant import RELOAD_SENTINEL_STAYS_IN_LOREGARDEN
from loregarden.services.rework_cap_checks import REWORK_PAUSES_STAND_ON_CHARGED_ROUNDS
from loregarden.services.runs.run_ending_invariants import (
    RUN_PARENTS_END_WITH_THEIR_RUN,
    RUNS_COMPLETE_ONCE,
)
from loregarden.services.runs.run_failure_invariant import FAILED_RUNS_HAVE_A_FAILURE_KIND
from loregarden.services.runs.run_output_sweep import SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES
from loregarden.services.runs.run_service import settle_stranded_stages
from loregarden.services.runs.run_usage_invariant import TERMINAL_RUNS_HAVE_A_USAGE_STATUS
from loregarden.services.scope_invariants import (
    DONE_TICKETS_HAVE_SETTLED_CRITERIA,
    FINDINGS_OUTLIVE_THEIR_SOURCE,
    UNDECIDED_FINDINGS_DO_NOT_RUN,
)
from loregarden.services.sibling_overlap_strands import (
    tickets_stranded_by_a_refused_overlap_wait,
)
from loregarden.services.squash_twin_sweep import record_twins, twinned_branches
from loregarden.services.stages.stage_liveness import stranded_running_tickets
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
from loregarden.services.superseded_report_blocks import REQUEUES_SUPERSEDE_EARLIER_REPORTS
from loregarden.services.symbol_map.contents import UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED
from loregarden.services.symbol_map.idle_partitions import IDLE_SYMBOL_MAP_PARTITIONS_RETIRE
from loregarden.services.symbol_map.partitions import (
    orphaned_partitions,
    retire_orphaned_partitions,
)
from loregarden.services.terminal_stage_sweep import (
    finish_cleared_landings,
    tickets_whose_landing_cleared,
)
from loregarden.services.tickets.ticket_dependencies import (
    ancestor_waits,
    drop_ancestor_waits,
    wait_loops,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.transcript_invariant import STORED_TRANSCRIPTS_ARE_BOUNDED
from loregarden.services.tree_publish_scheduler import (
    close_held_cards,
    published_cards_held,
)
from loregarden.services.unasked_awaits import unasked_awaits
from loregarden.services.unavailable_gate_blocks import (
    refile_as_harness,
    work_blocks_from_unavailable_gates,
)
from loregarden.services.ungated_stage_invariant import NO_STAGE_RUNS_PAST_AN_UNRUN_GATE
from loregarden.services.unjudged_gate_invariant import UNJUDGED_GATES_CLOSE
from loregarden.services.unpublished_trees import publish_trees as _publish_unpublished_trees
from loregarden.services.unpublished_trees import violations as _unpublished_tree_violations
from loregarden.services.unresolved_ledger import (
    detect_unaudited_open_shrink as _detect_open_shrink_findings,
)
from loregarden.services.unresolved_ledger import (
    repair_unaudited_open_shrink as _repair_open_shrink_findings,
)
from loregarden.services.unrun_gate_resume import UNRUN_GATES_RETRY
from loregarden.services.usage_limit_invariant import USAGE_LIMIT_BLOCKS_ARE_PARKED
from loregarden.services.ux_answers_readability import LATEST_UX_ANSWERS_IS_READABLE
from loregarden.services.ux_answers_revisions import NEWEST_DESIGN_OUTPUT_IS_READ
from loregarden.services.waiting_approval_invariant import FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL
from loregarden.services.workspace_hold_invariant import WORKSPACE_HOLDS_NAME_A_LIVE_GAP
from loregarden.services.workspace_repo_invariant import LIVE_WORKSPACES_HAVE_REAL_REPOS
from loregarden.services.workspace_slug_invariant import (
    WORKSPACE_SLUGS_ARE_BARE_PATH_SEGMENTS,
)
from loregarden.services.worktree_invariants import (
    ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT,
    CHECKOUTS_KEEP_THEIR_BRANCH,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT,
    FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK,
    FINISHED_TICKETS_LEAVE_NO_LANDED_BRANCH,
    FINISHED_TICKETS_RELEASE_LANDED_TREES,
    WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _tickets(session: Session, violations: Sequence[Violation]) -> list[Ticket]:
    tickets = (session.get(Ticket, v.subject_id) for v in violations)
    return [ticket for ticket in tickets if ticket is not None]


def _unsettled_blocks(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's `updated_at`: a block has no timestamp of its own."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id} on '{ticket.workflow_stage_key}': "
            f"{ticket.blocking_issues}",
        )
        for ticket in unclassified_blocks(session)
    ]


def _settle_blocks(session: Session, violations: Sequence[Violation]) -> int:
    return settle_unclassified_blocks(session, _tickets(session, violations))


def _gate_parked(session: Session) -> list[Violation]:
    """`entered_at` is when the parking orchestration finished."""
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.run.finished_at,
            detail=f"{item.ticket.external_id} parked at '{item.ticket.workflow_stage_key}' "
            f"by an exhausted gate ({item.run.run_code})",
        )
        for item in parked_by_gate(session)
    ]


def _block_gate_parked(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return block_parked(
        session, [item for item in parked_by_gate(session) if item.ticket.id in wanted]
    )


def _cleared_landings(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=None,
            detail=f"{ticket.external_id}'s landing would now succeed",
        )
        for ticket in tickets_whose_landing_cleared(session)
    ]


def _finish_landings(session: Session, violations: Sequence[Violation]) -> int:
    # Re-detect rather than trust the list: finishing is a write to git, and the
    # read that justified it must be this pass's.
    wanted = {v.subject_id for v in violations}
    tickets = [t for t in tickets_whose_landing_cleared(session) if t.id in wanted]
    return len(finish_cleared_landings(session, tickets))


def _retried_refusals(session: Session) -> list[Violation]:
    """Blocked landings verified again at tips a standing refusal already named.

    Shells out to `rev-parse` (four calls) per blocked ticket with a receipt: a
    handful of rows, and no suite runs. `entered_at` is the retry's receipt.
    """
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.retry.at,
            detail=(
                f"{item.ticket.external_id}'s landing was verified again at "
                f"{item.retry.source_sha[:12]} onto {item.retry.target_sha[:12]} after a "
                f"{item.first.outcome.value} refusal at the same tips"
            ),
        )
        for item in landings_retried_on_refused_tips(session)
    ]


def _held_cards(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.card.id,
            ticket_id=item.root.id,
            entered_at=None,
            detail=f"{item.root.external_id}: {item.held}",
        )
        for item in published_cards_held(session)
    ]


def _close_cards(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return close_held_cards(
        session, [item for item in published_cards_held(session) if item.card.id in wanted]
    )


def _ghost_lanes(session: Session) -> list[AgentSlot]:
    """Slots that read busy, name no occupant, and whose claim may be taken.

    The two legal ways a slot holds no ids are excluded by the same predicate
    the lane and the sweep answer from, which is what makes `DEFECT` an honest
    policy here rather than a guard that cries wolf:

    - a slot just taken by `claim_free_slot` and not yet bound — both ids are
      null on purpose, and it is inside `RESERVATION_GRACE`;
    - a slot held for repair — it names its occupant, so it is not busy with
      *nothing* at all, and the hold `reconcile_slots` recognises by that id
      survives this pass untouched.

    "Busy with an occupant that finished" is deliberately not here: that is the
    ordinary residue `reconcile_slots` has swept since before 775, and a
    detector merging the two would report a DEFECT re-entry every time a run
    exited uncleanly.
    """
    now = utcnow()
    return [
        slot
        for slot in session.exec(
            select(AgentSlot)
            .where(AgentSlot.is_available == False)  # noqa: E712
            .order_by(col(AgentSlot.slot_number))
        ).all()
        if slot_is_busy_with_nothing(slot) and not claim_is_fresh(slot, now=now)
    ]


def _busy_lanes_with_no_occupant(session: Session) -> list[Violation]:
    """`entered_at` is `assigned_at`: when the lane was taken is the only date a
    slot carries, and it is the right one — the claim is what was never undone."""
    violations: list[Violation] = []
    for slot in _ghost_lanes(session):
        last = last_lane_entry(session, slot.slot_number)
        violations.append(
            Violation(
                subject_id=slot.id,
                ticket_id=last.ticket_id if last else None,
                entered_at=slot.assigned_at,
                detail=(
                    f"lane {slot.slot_number} reads busy with no occupant "
                    f"(claimed {slot.assigned_at}); nothing can release it"
                ),
            )
        )
    return violations


def _reclaim_busy_lanes(session: Session, violations: Sequence[Violation]) -> int:
    """Give back exactly the lanes this pass detected, re-reading each first.

    The existing ghost reclaim, narrowed to these subjects — not a call to
    `reconcile_slots`, which would also reclaim rows this pass never detected
    and never reported, while the count said it repaired one. Re-detecting is
    what keeps a reservation that took the lane between the two reads: detect
    and repair are two reads of a world that moves.
    """
    wanted = {v.subject_id for v in violations}
    repaired = 0
    for slot in _ghost_lanes(session):
        if slot.id not in wanted:
            continue
        release_slot(session, slot)
        record_ghost_reclaim(session, slot)
        repaired += 1
    return repaired


def _landed_with_uncommitted_work(session: Session) -> list[Violation]:
    """Done tickets whose live worktree still holds their own uncommitted work.

    Only trees that outlived their ticket: `worktree_lifecycle` keeps a dirty
    tree rather than delete work, so these are exactly the trees it kept.
    `entered_at` is the ticket's `resolved_at`, the landing that left them.
    """
    rows = session.exec(
        select(Ticket, Worktree)
        .join(Worktree, col(Worktree.ticket_id) == col(Ticket.id))
        .where(
            Ticket.state == TicketState.DONE,
            Worktree.state == WorktreeState.ACTIVE,
            col(Worktree.chat_session_id).is_(None),
        )
    ).all()
    found: list[Violation] = []
    for ticket, worktree in rows:
        workspace = workspace_for_ticket(session, ticket)
        # A nightly canary lands nothing; its settle removes the tree whole.
        if workspace is None or canary_run_for(session, ticket) is not None:
            continue
        try:
            paths = uncommitted_at_landing(session, ticket, workspace)
        except RuntimeError:
            # Not "clean": logged where the handler shows it, and read again
            # next pass. One unreadable tree must not hide every other one.
            logger.warning("Could not read %s's worktree", ticket.external_id, exc_info=True)
            continue
        if paths:
            found.append(
                Violation(
                    subject_id=worktree.id,
                    ticket_id=ticket.id,
                    entered_at=ticket.resolved_at,
                    # Files before the tree: the finding keeps only the first
                    # _DETAIL_LIMIT characters, and a long worktree path in front
                    # once pushed the file names (what a person acts on) out of it.
                    detail=f"{ticket.external_id}: {len(paths)} file(s) uncommitted "
                    f"({', '.join(paths)}) in {worktree.worktree_path}",
                )
            )
    return found


#: When the land-verification receipt's writer landed, and so the line between
#: backlog and re-entry for `LAND_VERIFICATION_RAN`. One constant, shared by the
#: registration and by the detector's own bound: two copies is two answers to
#: "what is backlog?", and the one that drifts is the detector's — which is the
#: one that decides whether eighty old landings are reported.
#:
#: Measured on the live database read-only 2026-10-23: 1,844 tickets, 474
#: `done`, 80 `done` with a `landed_sha`, and 0 land-verification receipts of any
#: kind, because no landing had ever written one. Unbounded, the first reconcile
#: tick after boot would upsert 80 `invariant_unrepaired` findings and
#: auto-create one escalation Bug listing all 80 by external id — and
#: `run_invariant` re-reports the pre-`since` backlog on EVERY pass for a
#: report-only invariant, so it is not self-limiting.
#:
#: The date is the day AFTER this change lands, not the day of it. A landing
#: earlier on the SAME day predates the writer by hours and has no receipt, so a
#: bound of the landing day reports it as re-entry: measured against a copy of
#: the live database, six loregarden landings from 00:29 to 07:28 on 2026-10-23
#: fell at or after a 2026-10-23 bound, which is six findings and an escalation
#: Bug on the first pass where AC10 requires zero. `Invariant.since` is a date
#: and `invariants._since` reads it as that day's midnight, so the first whole
#: day every landing can carry a receipt is the first day in range.
LAND_VERIFICATION_SINCE = date(2026, 10, 24)


def _landed_without_a_verified_suite(session: Session) -> list[Violation]:
    """Done tickets whose recorded landing has no passing land-verification receipt.

    Pure database reads (plus the workspace's own orchestration profile): `state
    == DONE`, a non-empty `landed_sha`, no `ArtifactKind.LAND_VERIFICATION`
    artifact whose `content_json.status` is `passed`, and a `resolved_at` at or
    after `LAND_VERIFICATION_SINCE`. It runs no suite and shells out to nothing,
    deliberately: the reconcile tick is 30s, the suite is 901s, collection alone
    is 21s, and `test_invariants.py` runs every detector inside pytest. R3's
    receipt is the record this reads instead.

    Three conditions are easy to misread, so all three are stated:

    - A ticket with no `landed_sha` is never a violation. There is no landing to
      judge; the Outputs tab shows its "No outputs yet" empty state, and a
      detector that read that as a failure would report every done ticket closed
      without landing.
    - An UNDATED landing (`resolved_at is None`) is left alone. That INVERTS
      `invariants._entered_after`'s documented "unknown entry time counts as
      re-entry" default, on purpose: `resolved_at` is stamped when a ticket
      resolves, so a landing this detector cannot date is by construction one
      that predates the receipt writer and `since`. Erring towards silence is
      the opposite of the framework's default, which is why it says so here
      rather than leaving a reader to meet it as a bug.
    - A landing in a workspace that verifies NOTHING is not a per-landing
      violation, because the invariant's `DEFECT` re-entry says "a writer is
      supposed to make this unreachable" and in that workspace no writer is.
      `land_verifier` returns `GateOutcome.DISABLED` when `land_verify_commands`
      is empty and `record_land_verification` writes that verdict as `disabled`,
      never `passed` — so every landing in a workspace on `default.yaml`'s empty
      list would be a permanent violation that report-only never clears, one
      finding per landing and one escalation Bug per workspace, for a workspace
      sitting in its documented off state.

      That off state is still reported, once: `_workspace_verifies_no_landing`
      is ONE workspace-scoped violation naming the workspace and how many
      landings it covers. One finding, not N, and emptying
      `land_verify_commands` therefore cannot make this detector silent — which
      is the blindness the plan stage warned the substitute detector had.

    Condition "no PASSING receipt" is not "no receipt": a verified landing
    re-landed later writes a `disabled`/`already_contained` row beside the
    passing one, and reading "the latest receipt" would turn that into a
    violation. A contained landing from a ticket whose runs all recorded writing
    nothing is covered too: no candidate existed, and none of the ticket's code
    moved. `land_verification_coverage` holds both readings.

    `entered_at` is the ticket's `resolved_at` — `Ticket` carries no landing
    timestamp, and `_landed_with_uncommitted_work` makes the same choice for the
    same reason.
    """
    since = datetime(
        LAND_VERIFICATION_SINCE.year,
        LAND_VERIFICATION_SINCE.month,
        LAND_VERIFICATION_SINCE.day,
        tzinfo=timezone.utc,
    )
    landed = [
        ticket
        for ticket in session.exec(
            select(Ticket).where(
                col(Ticket.state) == TicketState.DONE,
                col(Ticket.landed_sha) != "",
            )
        ).all()
        if _resolved_at_or_after(ticket, since)
    ]
    if not landed:
        return []
    by_workspace: dict[str | None, list[Ticket]] = {}
    for ticket in landed:
        by_workspace.setdefault(ticket.workspace_id, []).append(ticket)
    violations: list[Violation] = []
    judged: list[Ticket] = []
    for tickets in by_workspace.values():
        workspace = workspace_for_ticket(session, tickets[0])
        if workspace is not None and not resolve_git_automation(workspace).land_verify_commands:
            violations.append(_workspace_verifies_no_landing(workspace, tickets))
            continue
        # A landing with no workspace row to resolve a profile from is judged
        # per-landing: its arming cannot be read either way, and the framework's
        # default for what a detector cannot determine is to report it.
        judged.extend(tickets)
    if not judged:
        return violations
    covered = covered_landings(session, judged)
    violations.extend(
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.resolved_at,
            detail=(
                f"{ticket.external_id} landed on {ticket.landed_branch} at "
                f"{ticket.landed_sha[:12]} with no passing land_verification receipt"
            ),
        )
        for ticket in judged
        if ticket.id not in covered
    )
    return violations


def _workspace_verifies_no_landing(workspace: Workspace, landings: Sequence[Ticket]) -> Violation:
    """The one violation for a workspace whose profile verifies no landing at all.

    Workspace-scoped by `subject_id`, so `record_findings` upserts one finding
    and `escalate_invariant_reentries` files one Bug however many landings the
    workspace has. It still has to hang on a ticket (`artifacts.ticket_id` is
    NOT NULL, and `invariants._report` only logs a ticketless violation), so it
    hangs on the most recent landing it covers, named in the detail beside the
    count — the landing an operator would open first.
    """
    most_recent = max(landings, key=lambda ticket: (_at_utc(ticket.resolved_at), ticket.id))
    return Violation(
        subject_id=workspace.id,
        ticket_id=most_recent.id,
        entered_at=most_recent.resolved_at,
        detail=(
            f"workspace {workspace.slug} verifies no landing: land_verify_commands is empty "
            f"in its orchestration profile, so each of its {len(landings)} landing(s) since "
            f"{LAND_VERIFICATION_SINCE.isoformat()} wrote a 'disabled' receipt and none can "
            f"ever pass (most recent: {most_recent.external_id} on "
            f"{most_recent.landed_branch} at {most_recent.landed_sha[:12]})"
        ),
    )


def _resolved_at_or_after(ticket: Ticket, since: datetime) -> bool:
    """Whether the ticket resolved at or after `since`; False when undated."""
    if ticket.resolved_at is None:
        return False
    return _at_utc(ticket.resolved_at) >= since


def _at_utc(value: datetime | None) -> datetime:
    """One timestamp comparable with another: SQLite hands back naive UTC, and a
    row written in the same process is aware, so ordering two landings without
    this raises rather than answering."""
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


EVERY_BLOCK_IS_SETTLED = Invariant(
    name="every_block_is_settled",
    ticket="lg-workflow-integrity-802",
    statement="every blocked ticket has a block kind and a recorded repair decision",
    detect=_unsettled_blocks,
    repair=_settle_blocks,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 9, 24),
    prevented_by=(
        "server/tests/test_block_settlement.py"
        "::test_every_writer_claiming_to_settle_actually_calls_the_helper"
    ),
)

EXHAUSTED_GATES_BLOCK = Invariant(
    name="exhausted_gates_block_their_ticket",
    ticket="lg-milestone-that-1432",
    statement=(
        "no ticket waits at a pending stage behind an orchestration an exhausted gate "
        "ended SUCCEEDED"
    ),
    detect=_gate_parked,
    repair=_block_gate_parked,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 23),
    prevented_by=(
        "server/tests/test_transition_gate_reroute.py"
        "::test_autofix_agent_fallback_retries_inline_then_pauses_after_max_attempts"
    ),
)

LANDING_BLOCKS_CLEAR = Invariant(
    name="landing_blocks_clear_with_their_cause",
    ticket="lg-milestone-that-928",
    statement="no ticket stays blocked by a landing that would now succeed",
    detect=_cleared_landings,
    repair=_finish_landings,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 10, 20),
    expected_because=(
        "a landing conflict is cleared outside the control plane: resolved and merged by "
        "hand, or the target branch moved under it"
    ),
)

REFUSED_LANDINGS_WAIT_FOR_A_CHANGE = Invariant(
    name="refused_landings_wait_for_a_change",
    ticket="lg-milestone-that-2284",
    statement="no landing is verified again at tips its standing refusal already named",
    detect=_retried_refusals,
    # Report-only: the ticket is rightly blocked, and only a new commit on the
    # branch or the target (or a person) gives the landing another answer.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    # The guard that covers every writer: `land_ticket` itself refuses standing
    # tips (#904, merged 2026-11-18 20:39 UTC). The 2026-11-07 guard sat only in
    # the terminal sweep, so the orchestrator's finish and the MCP tool kept
    # retrying (lg-protocol-executors-1612 on 11-13, lg-run-economics-2636 on
    # 11-16); dating re-entry from it blamed this test for writers it never had.
    since=date(2026, 11, 19),
    prevented_by=(
        "server/tests/test_terminal_stage_sweep.py"
        "::test_land_ticket_itself_does_not_run_the_suite_again_on_refused_tips"
    ),
    unrepaired_action=(
        "Read the refusal on the ticket's Outputs tab, fix the branch (or wait out a "
        "timeout), then land it again"
    ),
)

PUBLISH_CARDS_CLOSE = Invariant(
    name="publish_cards_close_once_landed",
    ticket="lg-milestone-that-1032",
    statement="no publish or UX-answers card stays pending once its base holds the tree's work",
    detect=_held_cards,
    repair=_close_cards,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 10, 20),
    expected_because="a published PR is merged on GitHub by a person, not by the control plane",
)

EVERY_BUSY_LANE_HAS_AN_OCCUPANT = Invariant(
    name="every_busy_lane_has_an_occupant",
    ticket="lg-milestone-that-775",
    statement="no execution slot reads busy with no occupant",
    detect=_busy_lanes_with_no_occupant,
    repair=_reclaim_busy_lanes,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 9, 21),
    prevented_by=(
        "server/tests/test_queue_lanes.py"
        "::test_completion_releases_the_slot_the_entry_names_even_with_its_ids_cleared"
    ),
)


def _stranded_running(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's `updated_at`: a stage row has no timestamp of its own."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id} reads running at '{ticket.workflow_stage_key}' "
            "with no agent run, orchestration or fan-out behind it",
        )
        for ticket in stranded_running_tickets(session)
    ]


def _rerun_stranded(session: Session, violations: Sequence[Violation]) -> int:
    """Settle each as stranded (re-checked there), then re-run it on its retry budget.

    A stage past its budget, or one an outside harness or a person's stop owns,
    stays blocked with its settlement saying why.
    """
    settled = [
        ticket.id
        for violation in violations
        for ticket in settle_stranded_stages(session, ticket_id=violation.subject_id)
    ]
    if settled:
        resume_stranded_stages(session, ticket_ids=settled)
    return len(settled)


RUNNING_STAGES_HAVE_A_LIVE_RUN = Invariant(
    name="running_stages_have_a_live_run",
    ticket="lg-tickets-reach-2975",
    statement=(
        "no ticket's stage reads running without a live agent run, a live orchestration "
        "or an open fan-out behind it"
    ),
    detect=_stranded_running,
    repair=_rerun_stranded,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 5),
    prevented_by=(
        "server/tests/test_stage_liveness.py"
        "::test_every_writer_of_running_leaves_something_live_behind"
    ),
)


def _twinned(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=None,
            detail=f"{item.branch} holds {item.twin.on_branch[:12]}, a copy of "
            f"{item.twin.on_target[:12]} on {item.target} with none of its history",
        )
        for item in twinned_branches(session)
    ]


def _record_twins(session: Session, violations: Sequence[Violation]) -> int:
    # Re-detect rather than trust the list: recording moves a ref, and the read
    # that justified it must be this pass's.
    wanted = {v.subject_id for v in violations}
    return record_twins(
        session, [item for item in twinned_branches(session) if item.ticket.id in wanted]
    )


TICKET_BRANCHES_HOLD_HISTORY = Invariant(
    name="ticket_branches_hold_their_targets_history",
    ticket="lg-external-harness-1318",
    statement=(
        "no open ticket's branch holds a squash of its integration branch in place of "
        "the branch's history"
    ),
    detect=_twinned,
    repair=_record_twins,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 20),
    prevented_by=(
        "server/tests/test_publish_tree.py"
        "::test_the_root_pushes_its_integration_branch_and_records_the_tip"
    ),
)


def _releasable(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=None,
            detail=f"{ticket.external_id} ({ticket.state.value}) waits on nothing unmet",
        )
        for ticket in releasable_tickets(session)
    ]


def _release(session: Session, violations: Sequence[Violation]) -> int:
    return len(release_tickets(session, _tickets(session, violations)))


HELD_TICKETS_RESUME = Invariant(
    name="held_tickets_resume_when_their_prerequisites_land",
    ticket="lg-milestone-that-1315",
    statement=(
        "no ticket held or parked on prerequisites stays waiting once every one of them "
        "is done and landed"
    ),
    detect=_releasable,
    repair=_release,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 10, 21),
    expected_because=(
        "a prerequisite landing is the event the hold waits for; nothing resumes the held "
        "ticket at that moment, so every release starts here"
    ),
)

NO_TICKET_IS_BLOCKED_BY_A_LIVE_RUN = Invariant(
    name="no_ticket_is_blocked_by_a_live_run_refusal",
    ticket="lg-milestone-that-1216",
    statement=("no ticket is blocked because a start met an orchestration already doing the work"),
    detect=tickets_blocked_by_a_live_run_refusal,
    # Report-only: restarting a drive spends agent turns, and whether the
    # subtree should run on is the operator's call (1216's should not have).
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 7),
    prevented_by=(
        "server/tests/test_child_run_wait.py"
        "::test_the_pass_waits_for_the_other_run_and_judges_the_child_by_it"
    ),
    unrepaired_action=(
        "The run it names finished the work. Requeue the ticket, then start its drive "
        "again if its subtree should run on"
    ),
)


NO_TICKET_IS_STRANDED_BY_A_REFUSED_OVERLAP_WAIT = Invariant(
    name="no_ticket_is_stranded_by_a_refused_overlap_wait",
    ticket="lg-workflow-integrity-2861",
    statement=(
        "no ticket is blocked because a Wait on an overlapping sibling was refused as a loop"
    ),
    detect=tickets_stranded_by_a_refused_overlap_wait,
    # Report-only: the ticket goes first, and that means restarting its drive,
    # which spends agent turns on work the operator may have set aside.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 1),
    prevented_by=(
        "server/tests/test_sibling_overlap_park.py"
        "::test_wait_on_a_sibling_already_waiting_for_the_ticket_lets_it_go_first"
    ),
    unrepaired_action=(
        "The sibling it names already waits for this ticket. Requeue the ticket at its "
        "blocked stage, then start its orchestration so it runs first"
    ),
)


def _open_workflows(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.entered_at,
            detail=f"{item.ticket.external_id} is {item.ticket.state.value} with "
            f"{', '.join(item.open_stages) or 'its cursor'} open "
            f"('{item.ticket.workflow_stage_key}/{item.ticket.workflow_stage_status.value}')",
        )
        for item in open_workflows(session)
    ]


def _close_workflows(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return close_workflows(session, [w for w in open_workflows(session) if w.ticket.id in wanted])


CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS = Invariant(
    name="closed_tickets_have_closed_workflows",
    ticket="lg-workflow-integrity-1328",
    statement="no done or wont_do ticket has a stage pending, running, awaiting or blocked",
    detect=_open_workflows,
    repair=_close_workflows,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 20),
    prevented_by=(
        "server/tests/test_closed_workflow_guard.py"
        "::test_every_writer_leaves_a_closed_ticket_with_a_closed_workflow"
    ),
)


def _ancestor_waits(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.edge.id,
            ticket_id=item.dependent.id,
            entered_at=item.edge.created_at,
            detail=(f"{item.dependent.external_id} waits on ancestor {item.ancestor.external_id}"),
        )
        for item in ancestor_waits(session)
    ]


def _drop_ancestor_waits(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return drop_ancestor_waits(
        session, [item for item in ancestor_waits(session) if item.edge.id in wanted]
    )


NO_TICKET_DEPENDS_ON_AN_ANCESTOR = Invariant(
    name="no_ticket_depends_on_an_ancestor",
    ticket="lg-milestone-that-1604",
    statement=(
        "no ticket waits on its parent or any further ancestor; a parent is done only "
        "when its children are, so that edge deadlocks both"
    ),
    detect=_ancestor_waits,
    repair=_drop_ancestor_waits,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 26),
    prevented_by=("server/tests/test_ticket_dependencies.py::test_add_dependency_rejects_a_parent"),
)


def _wait_loops(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=loop.edge.id,
            ticket_id=loop.edge.ticket_id,
            entered_at=loop.edge.created_at,
            detail=f"a loop of waits nothing in can start: {' → '.join(loop.path)} → back",
        )
        for loop in wait_loops(session)
    ]


NO_WAIT_LOOP_THROUGH_A_PARENT = Invariant(
    name="no_wait_loop_through_a_parent",
    ticket="lg-milestone-that-1604",
    statement=(
        "no dependency edge closes a loop of waits, counting a parent's wait for its "
        "children as a wait"
    ),
    detect=_wait_loops,
    # Report-only: which edge in the loop is wrong is a planning decision.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 13),
    prevented_by=(
        "server/tests/test_ticket_dependencies.py"
        "::test_no_writer_closes_a_wait_loop_through_a_parent"
    ),
    unrepaired_action=(
        "Remove the edge in the loop that does not reflect a real order "
        "(loregarden_unlink_dependency), or move the ticket out from under its parent."
    ),
)


FOLLOW_UPS_LEAVE_THEIR_SOURCE = Invariant(
    name="follow_ups_leave_their_source",
    ticket="lg-milestone-that-2604",
    statement="no open follow-up finding is still parented under its open source",
    detect=follow_ups_under_their_source,
    # Report-only: where it can go, or whether it is the source's own work, is a scope decision.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 13),
    prevented_by=(
        "server/tests/test_finding_placement.py::test_no_writer_leaves_a_follow_up_under_its_source"
    ),
    unrepaired_action=(
        "Revise the decision (loregarden_decide_finding revise=true): amend, defer or drop, "
        "or move the finding beside its source."
    ),
)


LANDINGS_SURVIVE_THEIR_BRANCH = Invariant(
    name="landings_survive_their_branch",
    ticket="lg-milestone-that-2624",
    statement="no done ticket's landing is on neither its integration branch nor the base",
    detect=landings_lost_from_their_branch,
    # Report-only: recovering the work, or deciding it is not wanted, is a person's call.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 14),
    prevented_by=(
        "server/tests/test_landing_survival.py"
        "::test_no_writer_moves_an_integration_branch_off_a_landing_the_base_lacks"
    ),
    unrepaired_action=(
        "Recover the work: apply the landing's changes (git show <landed_sha>) onto its "
        "integration branch or the base, or reopen the ticket if the work is not wanted."
    ),
)


RUN_FILINGS_ARE_FINDINGS = Invariant(
    name="run_filings_are_findings",
    ticket="lg-milestone-that-2605",
    statement=(
        "no open ticket was created under a ticket during a run on it without a finding row, "
        "unless the run decomposes it"
    ),
    detect=unrecorded_children_of_a_run,
    # Report-only: whether the child is a finding or real decomposition is a person's call.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 13),
    prevented_by=(
        "server/tests/test_finding_placement.py"
        "::test_no_writer_creates_a_run_child_without_its_finding"
    ),
    unrepaired_action=(
        "Decide what the child is: move it beside its parent and decide its scope, or close it."
    ),
)


def _unasked_awaits(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's `updated_at`: a stage row has no timestamp of its own."""
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.ticket.updated_at,
            detail=f"{item.ticket.external_id} awaits a person at '{item.stage_key}' "
            "with no pending approval asking anyone",
        )
        for item in unasked_awaits(session)
    ]


def _rerun_unasked_awaits(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return rerun_unasked_awaits(
        session, [item for item in unasked_awaits(session) if item.ticket.id in wanted]
    )


AWAITING_STAGES_ARE_ASKED = Invariant(
    name="awaiting_stages_have_a_pending_approval",
    ticket="lg-workflow-integrity-1625",
    statement=(
        "no open ticket has a stage awaiting a person without a pending approval at that "
        "stage asking them"
    ),
    detect=_unasked_awaits,
    # Re-run, so the stage's own gate files the approval; blocked only when it
    # cannot be re-run (lg-tickets-reach-2975).
    repair=_rerun_unasked_awaits,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 27),
    prevented_by=(
        "server/tests/test_unasked_awaits.py"
        "::test_no_manual_writer_sets_awaiting_without_an_approval"
    ),
)


def _detect_unaudited_open_shrink(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.ticket_id,
            ticket_id=item.ticket_id,
            entered_at=item.entered_at,
            detail=item.detail,
        )
        for item in _detect_open_shrink_findings(session)
    ]


def _repair_unaudited_open_shrink(session: Session, violations: Sequence[Violation]) -> int:
    return _repair_open_shrink_findings(
        session, [item.ticket_id for item in violations if item.ticket_id]
    )


UNRESOLVED_OPEN_SHRINK_IS_AUDITED = Invariant(
    name="unresolved_open_shrink_is_audited",
    ticket="lg-verdict-outcome-136",
    statement=(
        "a name present on the previous unresolved_open snapshot and absent from the "
        "latest must have an unresolved_clear or unresolved_waiver row between them"
    ),
    detect=_detect_unaudited_open_shrink,
    repair=_repair_unaudited_open_shrink,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 28),
    prevented_by=(
        "server/tests/test_stage_verdict_writers.py::test_every_unresolved_writer_persists"
    ),
)


LANDED_WORK_IS_COMMITTED = Invariant(
    name="landed_work_is_committed",
    ticket="lg-milestone-that-1314",
    statement="no done ticket's worktree holds its own uncommitted work",
    detect=_landed_with_uncommitted_work,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 21),
    prevented_by=(
        "server/tests/test_stage_end_commit.py"
        "::test_succeeded_writing_stage_is_on_head_before_next_stage"
    ),
    unrepaired_action=(
        "Open the worktree the finding names. If the files are the ticket's work, commit them "
        "to its branch and land it again; if not, discard them with `git checkout -- <path>`. "
        "A clean tree is removed by the next startup's worktree sweep."
    ),
)

#: When `land_ticket` began refusing a landing that merged none of the ticket's
#: recorded work: the line between backlog and re-entry for
#: `LANDINGS_CARRY_THE_WORK`, shared with its detector's bound for the reason
#: `LAND_VERIFICATION_SINCE` gives.
LANDINGS_CARRY_THE_WORK_SINCE = date(2026, 11, 3)


def _done_without_their_work(session: Session) -> list[Violation]:
    """`entered_at` is `resolved_at`, as for `_landed_with_uncommitted_work`."""
    since = datetime(
        LANDINGS_CARRY_THE_WORK_SINCE.year,
        LANDINGS_CARRY_THE_WORK_SINCE.month,
        LANDINGS_CARRY_THE_WORK_SINCE.day,
        tzinfo=timezone.utc,
    )
    return [
        Violation(
            subject_id=found.ticket.id,
            ticket_id=found.ticket.id,
            entered_at=found.ticket.resolved_at,
            detail=f"{found.ticket.external_id} is done but {found.reason}",
        )
        for found in done_tickets_that_landed_nothing(session, since)
    ]


LANDINGS_CARRY_THE_WORK = Invariant(
    name="landings_carry_the_work",
    ticket="lg-verified-handoff-1158",
    statement=(
        "no done ticket whose runs recorded changed paths reached done on a landing that "
        "merged none of them"
    ),
    detect=_done_without_their_work,
    # Report-only: whether the work exists somewhere else, or was lost, is a
    # person's to find out; the control plane cannot commit it for them.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=LANDINGS_CARRY_THE_WORK_SINCE,
    prevented_by=(
        "server/tests/test_landing_carried_work.py"
        "::test_no_ok_exit_of_land_ticket_merges_nothing_a_writing_ticket_recorded"
    ),
    unrepaired_action=(
        "Look for the paths the finding names on the ticket's branch, in its worktree and on "
        "the base. If the work is lost, reopen the ticket; if another change delivered it, "
        "note that change on the ticket."
    ),
)

LAND_VERIFICATION_RAN = Invariant(
    name="land_verification_ran",
    ticket="lg-milestone-that-1419",
    statement=(
        "every recorded landing has a passing land-verification receipt, or merged "
        "nothing from a ticket whose runs wrote nothing"
    ),
    detect=_landed_without_a_verified_suite,
    # Report-only: only a person can run a suite and judge what it says. A
    # repair here would be the control plane deciding its own landing passed.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=LAND_VERIFICATION_SINCE,
    prevented_by=(
        "server/tests/test_land_verification_receipt.py"
        "::test_every_landing_that_records_a_landed_sha_writes_a_receipt"
    ),
    unrepaired_action=(
        "Run `uv run --directory server pytest -q -n auto` against the ticket's landed "
        "branch. If it is red, reopen the ticket with the failing test named; if it is "
        "green, record the verdict on the ticket."
    ),
)


DONE_TICKET_SHIP_IS_OBSERVABLE = Invariant(
    # Spelled out, not imported: `pr_fix_coverage_check` reads names off this
    # file without importing it. test_done_ticket_ship finds it by
    # `done_ticket_ship.INVARIANT_NAME`, so the two cannot drift.
    name="done_ticket_ship_is_observable",
    ticket="lg-verdict-outcome-1630",
    statement=(
        "no done ticket's carrying pull request is open with a failing or pending required "
        "check, and no done ticket's published branch never reached a remote"
    ),
    # The recorded probe, not a live `gh` pass: `reconciliation` asks GitHub once
    # per tick through `done_ticket_ship`, and a probe that could not ask
    # contributes nothing here rather than reading as every ship green.
    detect=_recorded_ship_violations,
    repair=None,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 10, 28),
    expected_because=(
        "a ticket's state is derived from its stage map alone, so done is reached before any "
        "remote check has run; the gate stage grades a local worktree"
    ),
    unrepaired_action=(
        "Open the pull request the finding names and fix or merge it; if the finding says the "
        "branch never reached remote, push the published branch from the ticket's PR tab."
    ),
)


LANDED_WORK_REACHES_THE_BASE = Invariant(
    name="landed_work_reaches_the_base",
    ticket="lg-milestone-that-1995",
    statement=(
        "no integration branch holds landed work its base lacks with no publish running, "
        "none of its tip, and no publish card filed since its tip"
    ),
    detect=_unpublished_tree_violations,
    repair=_publish_unpublished_trees,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 3),
    prevented_by=(
        "server/tests/test_unpublished_trees.py"
        "::test_every_way_a_landing_ends_leaves_its_tree_delivered_or_carded"
    ),
)


def _unavailable_gate_work_blocks(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=block.ticket.id,
            ticket_id=block.ticket.id,
            entered_at=block.classified_at,
            detail=f"blocked as work on '{block.stage_key}', where the gate never ran",
        )
        for block in work_blocks_from_unavailable_gates(session)
    ]


def _refile_as_harness(session: Session, violations: Sequence[Violation]) -> int:
    return refile_as_harness(session, [violation.subject_id for violation in violations])


UNAVAILABLE_GATES_ARE_NOT_WORK = Invariant(
    name="unavailable_gates_are_not_work_blocks",
    ticket="lg-machine-resource-2112",
    statement=(
        "no ticket is blocked as work by a gate that never ran: an UNAVAILABLE gate graded "
        "nothing, so its block is the machine's (harness)"
    ),
    detect=_unavailable_gate_work_blocks,
    repair=_refile_as_harness,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 4),
    prevented_by=(
        "server/tests/test_unavailable_gate_is_not_work.py"
        "::test_an_unavailable_gate_blocks_as_harness_with_the_true_reason"
    ),
)


CAPACITY_WAITS_ARE_NOT_WORK = Invariant(
    name="capacity_waits_are_not_work_blocks",
    ticket="lg-milestone-that-1431",
    statement=(
        "no ticket is blocked as work by a run that never got machine capacity: no agent "
        "looked at the work, so the block is the machine's (harness)"
    ),
    detect=capacity_block_violations,
    repair=refile_capacity_violations,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 6),
    prevented_by=(
        "server/tests/test_orchestration_capacity.py"
        "::test_a_run_that_could_not_get_capacity_blocks_as_harness_not_work"
    ),
)

PARENTS_CLOSE_WITH_THEIR_OWN_WORK = Invariant(
    name="parents_close_with_their_own_work_landed",
    ticket="lg-milestone-that-2604",
    statement=(
        "no parent is closed as its children's summary while its own branch holds work "
        "that is on neither its target nor the base"
    ),
    detect=parents_closed_without_their_work,
    # Report-only: reopening re-drives work that may be stale or have reached
    # the base another way; only a person knows which.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 13),
    prevented_by=(
        "server/tests/test_parent_own_work.py"
        "::test_no_closing_path_closes_a_parent_over_its_own_unlanded_work"
    ),
    unrepaired_action=(
        "Land its branch (loregarden_land_ticket), or, if the work reached the base another "
        "way or is not wanted, say so on the ticket and leave it closed."
    ),
)


CAPACITY_BLOCKS_RESUME = Invariant(
    name="capacity_blocks_resume_when_the_line_clears",
    ticket="lg-machine-resource-2621",
    statement=(
        "no ticket a capacity wait blocked stays blocked, with nothing driving it, once no "
        "lease is waiting for capacity"
    ),
    detect=cleared_capacity_violations,
    repair=resume_cleared_capacity_blocks,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 11, 13),
    expected_because=(
        "a busy machine blocks a stage legitimately: the line stalls behind long holders "
        "(a pre-push suite, a docker stack) and clears when they finish"
    ),
)


TICKETS_ARE_CREATED_UNDER_THE_SIZE_CAPS = Invariant(
    name="tickets_are_created_under_the_size_caps",
    ticket="lg-milestone-that-2250",
    statement="no ticket is created over a write-time size cap",
    detect=tickets_over_a_write_cap,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 5),
    prevented_by=(
        "server/tests/test_ticket_size_guard.py"
        "::test_every_ticket_content_writer_is_a_guarded_seam_or_a_named_exception"
    ),
    unrepaired_action=(
        "Split the ticket the finding names: file a sibling under the same parent with "
        "loregarden_create_ticket and depends_on set to it, move the overflowing criteria or "
        "description text onto the sibling, then shorten this one. Never truncated "
        "automatically — only a person decides what a too-large ticket splits into, which is "
        "why this invariant reports rather than repairs; lg-milestone-that-2251 carries the "
        "existing population."
    ),
)


ORPHANED_SYMBOL_MAP_PARTITION = Invariant(
    name="orphaned_symbol_map_partition",
    ticket="lg-code-knowledge-281",
    statement="no symbol map partition records a checkout that is not on disk",
    detect=orphaned_partitions,
    repair=retire_orphaned_partitions,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 11, 17),
    expected_because=(
        "a partition is keyed to one checkout and this machine retires checkouts "
        "constantly — a ticket worktree is removed when its work lands, outside the "
        "control plane, and no writer can guard against the directory going away"
    ),
)


#: Ordered as `reconciliation.PERIODIC_STEPS` schedules them.
INVARIANTS: tuple[Invariant, ...] = (
    NO_TICKET_IS_BLOCKED_BY_A_REFUSED_LAUNCH,
    CLOSED_TICKETS_TAKE_NO_ANSWERS,
    CLEARED_PIECES_NAME_ADMITTED_EVIDENCE,
    DIFFS_SHOW_NO_DELETED_FILE_HEADER,
    EXTERNAL_RUNS_RECORD_THEIR_START,
    QUEUED_OVERRIDES_APPLY,
    RUNNING_STAGES_HAVE_A_LIVE_RUN,
    EVERY_BUSY_LANE_HAS_AN_OCCUPANT,
    WAITING_ENTRIES_HAVE_NO_LIVE_WORK,
    HELD_REPAIRS_READ_IN_PROGRESS,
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
    DONE_TICKETS_CARRY_NO_BLOCK,
    WONT_DO_TICKETS_CARRY_NO_BLOCK,
    BLOCK_REASONS_CARRY_NO_TERMINAL_CODES,
    BLOCK_REASONS_NAME_A_CAUSE,
    USAGE_LIMIT_BLOCKS_ARE_PARKED,
    CLOSED_TICKETS_HOLD_NO_PENDING_CARDS,
    CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS,
    QUESTIONS_AND_DECISIONS_ARE_ONE_ITEM,
    AWAITING_STAGES_ARE_ASKED,
    ORCHESTRATIONS_OUTLIVE_NO_DRIVER,
    # After the orphan sweep, which settles a still-active run; this takes failed ones.
    FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES,
    HELD_TICKETS_RESUME,
    WORKSPACE_HOLDS_NAME_A_LIVE_GAP,
    HANDOFFS_DEFER_NO_REQUIRED_ITEM,
    UNDECIDED_FINDINGS_DO_NOT_RUN,
    FINDINGS_OUTLIVE_THEIR_SOURCE,
    DONE_TICKETS_HAVE_SETTLED_CRITERIA,
    NO_TICKET_IS_BLOCKED_BY_A_LIVE_RUN,
    NO_TICKET_IS_STRANDED_BY_A_REFUSED_OVERLAP_WAIT,
    NO_TICKET_DEPENDS_ON_AN_ANCESTOR,
    LANDED_WORK_IS_COMMITTED,
    LANDINGS_CARRY_THE_WORK,
    LAND_VERIFICATION_RAN,
    LAND_VERIFICATION_RECEIPT_IS_SERVICE_WRITTEN,
    ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT,
    WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT,
    FINISHED_TICKETS_RELEASE_LANDED_TREES,
    FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK,
    FINISHED_TICKETS_LEAVE_NO_LANDED_BRANCH,
    CHECKOUTS_KEEP_THEIR_BRANCH,
    UNRESOLVED_OPEN_SHRINK_IS_AUDITED,
    PROVEN_EVIDENCE_IS_NOT_HELD_OPEN,
    REWORK_PAUSES_STAND_ON_CHARGED_ROUNDS,
    DONE_TICKET_SHIP_IS_OBSERVABLE,
    RUN_PARENTS_END_WITH_THEIR_RUN,
    LANDED_WORK_REACHES_THE_BASE,
    RUNS_COMPLETE_ONCE,
    FAILED_RUNS_HAVE_A_FAILURE_KIND,
    PRE_SPAWN_FAILURES_ARE_NOT_WORK,
    BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND,
    ORCHESTRATIONS_NAME_THEIR_STAGE,
    TERMINAL_RUNS_HAVE_A_USAGE_STATUS,
    STOPPED_RUNS_DO_NOT_STAY_IN_FLIGHT,
    FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL,
    IDLE_TICKETS_ARE_HELD,
    STALE_STAGE_CARDS_ARE_CLOSED,
    # After the stale-card close, so a gate whose stage moved on is closed, not signed.
    PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS,
    REQUEUES_SUPERSEDE_EARLIER_REPORTS,
    SPENT_REPORTS_RAISE_NO_OPEN_DECISION,
    ANSWERS_OUTRANK_THE_ASKING_RUN,
    UNJUDGED_GATES_CLOSE,
    NO_STAGE_RUNS_PAST_AN_UNRUN_GATE,
    TICKETS_ARE_CREATED_UNDER_THE_SIZE_CAPS,
    STOPPED_ENTRIES_OUTLIVE_NO_CLOSED_PR,
    STOPPED_CARDS_CLOSE_WHEN_QUEUED_AGAIN,
    QUEUED_ENTRIES_NAME_THE_CURRENT_HEAD,
    ORPHANED_SYMBOL_MAP_PARTITION,
    CONCLUDED_RUNS_GRADE_THEIR_LEARNINGS,
    BRIEFINGS_COUNT_WHAT_THEY_DELIVERED,
    UNSTARTED_RUNS_HOLD_NO_START_KEY,
    PARKED_STARTS_KEEP_THEIR_KEY,
    INTEGRATION_MERGE_RUNS_RECORD_THEIR_USAGE,
    NO_DIFF_TICKETS_WAIT_ON_NO_PLANNED_OVERLAP,
    IDLE_SYMBOL_MAP_PARTITIONS_RETIRE,
    SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES,
    STORED_TRANSCRIPTS_ARE_BOUNDED,
    UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED,
    NEWEST_DESIGN_OUTPUT_IS_READ,
    LATEST_UX_ANSWERS_IS_READABLE,
    FANOUT_ATTEMPTS_END_WITH_THEIR_RUN,
    SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE,
)
