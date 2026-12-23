"""Invariants over a ticket's landing and delivery: the merge, its branch, its publish.

Defined beside the adapters that feed them; `invariant_registry` lists them in
`INVARIANTS`. The land-verification receipt has its own module
(`land_verification_invariant`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, datetime, timezone

from loregarden.models.domain import (
    InvariantReentry,
    Ticket,
    TicketState,
    Worktree,
    WorktreeState,
)
from loregarden.services.canary_guard import canary_run_for
from loregarden.services.closed_sources import parents_closed_without_their_work
from loregarden.services.delivered_by_trailer import all_deliveries_on_the_base, record_deliveries
from loregarden.services.done_ticket_ship import (
    unprobed_workspaces,
)
from loregarden.services.done_ticket_ship import (
    violations_for_invariant as _recorded_ship_violations,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.landing_carried_work import done_tickets_that_landed_nothing
from loregarden.services.landing_refused import landings_retried_on_refused_tips
from loregarden.services.landing_survival_checks import landings_lost_from_their_branch
from loregarden.services.landing_uncommitted import uncommitted_at_landing
from loregarden.services.squash_twin_sweep import record_twins, twinned_branches
from loregarden.services.terminal_stage_sweep import (
    finish_cleared_landings,
    tickets_whose_landing_cleared,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_publish_scheduler import (
    close_held_cards,
    published_cards_held,
)
from loregarden.services.unpublished_trees import (
    hand_written_violations as _hand_written_tree_violations,
)
from loregarden.services.unpublished_trees import publish_trees as _publish_unpublished_trees
from loregarden.services.unpublished_trees import violations as _unpublished_tree_violations
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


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
                f"{item.first.outcome.value} refusal at the same tips, against the same inputs"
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
        "Read the landing's changes (git show <landed_sha>) against the base first. When the "
        "base already holds them — a tree squashed and published with no settled ref kept, so "
        "the landing is reachable from nothing while its work is on the base — record the "
        "publish that carried it with `loregarden_record_delivery`, naming what was read. "
        "Otherwise recover the work: apply the changes onto its integration branch or the "
        "base, or reopen the ticket if the work is not wanted."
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
    undetermined_workspaces=unprobed_workspaces,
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
    # Tips loregarden's own writers moved the branch to (the move ledger). A tip
    # from outside is `HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED`'s: no guard of
    # ours wrote it, so it cannot falsify one.
    statement=(
        "no integration branch holds landed work its base lacks with no publish running, "
        "none of its tip, and no publish card filed since its tip"
    ),
    detect=_unpublished_tree_violations,
    repair=_publish_unpublished_trees,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 3),
    # Every writer, not only the landing: refresh, repair and the merge turn
    # re-entered it in December while the guard drove the landing alone.
    prevented_by=(
        "server/tests/test_branch_movers_deliver.py"
        "::test_every_branch_mover_leaves_its_tree_delivered_or_carded"
    ),
)


HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED = Invariant(
    name="hand_written_integration_tips_are_published",
    ticket="lg-milestone-that-1995",
    statement=(
        "no integration branch whose tip came from outside loregarden holds landed work its "
        "base lacks with no publish running, none of its tip, and no publish card filed since"
    ),
    detect=_hand_written_tree_violations,
    repair=_publish_unpublished_trees,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 20),
    expected_because=(
        "people's own sessions commit to or update-ref an integration branch directly, which "
        "is allowed; no loregarden writer moved the tip (no IntegrationBranchMove row ends at "
        "it), so there is no publish hook to have run, and this pass is the publish. About 25 "
        "of landed_work_reaches_the_base's December re-entry passes were these"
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


def _delivered_outside_the_pipeline(session: Session) -> list[Violation]:
    """`entered_at` is `resolved_at`: the ticket reached the state when it closed."""
    return [
        Violation(
            subject_id=delivery.ticket.id,
            ticket_id=delivery.ticket.id,
            entered_at=delivery.ticket.resolved_at,
            detail=(
                f"{delivery.ticket.external_id} is done with no landing, and "
                f"{delivery.commit[:12]} on {delivery.base} names it"
            ),
        )
        for delivery in all_deliveries_on_the_base(session)
    ]


def _record_outside_deliveries(session: Session, violations: Sequence[Violation]) -> int:
    # Re-detect rather than trust the list: this writes a fact about history, and
    # the read that justifies it must be this pass's.
    wanted = {v.subject_id for v in violations}
    return record_deliveries(
        session, [d for d in all_deliveries_on_the_base(session) if d.ticket.id in wanted]
    )


DELIVERIES_OUTSIDE_THE_PIPELINE_ARE_RECORDED = Invariant(
    name="deliveries_outside_the_pipeline_are_recorded",
    ticket="lg-carry-product-3276",
    statement=(
        "no done ticket reads as having no landing while a commit on its base names it as "
        "the ticket it delivered"
    ),
    detect=_delivered_outside_the_pipeline,
    repair=_record_outside_deliveries,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 12),
    expected_because=(
        "work reaches the base without `land_ticket`: an interactive session's branch, "
        "opened as a plain pull request and merged on GitHub by a person"
    ),
)
