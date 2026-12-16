"""Invariants over worktree rows and the checkouts they name.

Split out of `invariant_registry`, which re-exports them and lists them in
`INVARIANTS`; each row family's detector and repair live in its own module.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path

from loregarden.models.domain import InvariantReentry
from loregarden.services.checkouts_without_their_branch import checkouts_without_their_branch
from loregarden.services.cleaned_worktree_rows import cleaned_rows_with_their_checkout
from loregarden.services.finished_ticket_branches import (
    delete_landed_finished_branches,
    finished_branches_already_landed,
)
from loregarden.services.finished_ticket_trees import (
    finished_trees_holding_unlanded_work,
    finished_trees_the_sweep_would_remove,
    release_finished_trees,
)
from loregarden.services.interrupted_releases import (
    cleaned_rows_still_registered,
    finish_interrupted_releases,
    parked_without_a_row,
    prune_registrations_of,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orphaned_worktree_rows import (
    rows_without_their_checkout,
    settle_rows_without_their_checkout,
)
from loregarden.services.stale_chat_checkouts import (
    advance_stale_chat_checkouts,
    stale_chat_checkouts,
)
from loregarden.services.stale_parked_at_rows import (
    clear_vanished_parked_at,
    rows_whose_parked_at_is_gone,
)
from loregarden.services.stale_ticket_checkouts import (
    align_stale_checkouts,
    stale_ticket_checkouts,
)
from sqlmodel import Session


def _rows_without_their_checkout(session: Session) -> list[Violation]:
    """`entered_at` is None: nothing stamps the moment a checkout left.

    `created_at` is when the row was cut, which is not when the directory went
    — and a `DEFECT`-style "entered after the guard landed" reading off it
    would call every pre-existing row a re-entry. The policy here is
    `EXPECTED` anyway, so the state is repaired rather than dated.

    The finding names the path, because that is what a person goes and looks
    at — and the row and its ticket too, because a row recording no path at
    all is also a violation, and "go and look at ''" is not something anyone
    can act on.
    """
    return [
        Violation(
            subject_id=row.id,
            ticket_id=row.ticket_id,
            entered_at=None,
            detail=f"worktree row {row.id} (ticket {row.ticket_id}) is active and records a "
            f"checkout at '{row.worktree_path}', which is not there",
        )
        for row in rows_without_their_checkout(session)
    ]


def _settle_rows_without_their_checkout(session: Session, violations: Sequence[Violation]) -> int:
    # Re-detect rather than trust the list: settling a row is a write, and the
    # reading that justified it must be this pass's.
    wanted = {v.subject_id for v in violations}
    return settle_rows_without_their_checkout(
        session, [row for row in rows_without_their_checkout(session) if row.id in wanted]
    )


ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT = Invariant(
    name="active_worktree_rows_have_their_checkout",
    ticket="lg-external-harness-1452",
    statement="no active worktrees row records a checkout that is not on disk",
    detect=_rows_without_their_checkout,
    repair=_settle_rows_without_their_checkout,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 10, 23),
    expected_because=(
        "an operator removes a checkout by hand, outside the control plane — `git worktree "
        "remove` in a terminal leaves the row with nothing to speak for, and no writer can "
        "guard against it"
    ),
)


def _rows_whose_parked_at_is_gone(session: Session) -> list[Violation]:
    """`entered_at` is None: nothing stamps the moment a park copy left.

    The finding names both paths, because that is what a person goes and looks
    at — and the row and its ticket too, because a vanished locator with no
    ticket attached is still a false record.
    """
    return [
        Violation(
            subject_id=row.id,
            ticket_id=row.ticket_id,
            entered_at=None,
            detail=f"worktree row {row.id} (ticket {row.ticket_id}) records parked_at "
            f"'{row.parked_at}', which is gone, while the checkout at "
            f"'{row.worktree_path}' is present",
        )
        for row in rows_whose_parked_at_is_gone(session)
    ]


def _clear_vanished_parked_at(session: Session, violations: Sequence[Violation]) -> int:
    # Re-detect rather than trust the list: clearing parked_at is a write, and
    # the reading that justified it must be this pass's. A PRESENT parked_at
    # at repair time is skipped — that locator is live.
    wanted = {v.subject_id for v in violations}
    return clear_vanished_parked_at(
        session, [row for row in rows_whose_parked_at_is_gone(session) if row.id in wanted]
    )


WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH = Invariant(
    name="worktree_parked_at_names_a_live_path",
    ticket="lg-external-harness-1416",
    statement="no worktrees row records a parked_at that is gone while its checkout is present",
    detect=_rows_whose_parked_at_is_gone,
    repair=_clear_vanished_parked_at,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 10, 25),
    expected_because=(
        "directory_release._restore's ERROR record asks a person to move it back by hand "
        "before the next sweep; doing that leaves parked_at naming a path that is gone "
        "while worktree_path is present"
    ),
    prevented_by=(
        "server/tests/test_worktree_lifecycle.py"
        "::test_every_writer_of_parked_at_sets_it_only_from_an_unrestored_release"
    ),
)


def _cleaned_rows_with_their_checkout(session: Session) -> list[Violation]:
    """`entered_at` is the row's `cleaned_at`: the moment a writer said it was gone."""
    return [
        Violation(
            subject_id=row.id,
            ticket_id=row.ticket_id,
            entered_at=row.cleaned_at,
            detail=f"worktree row {row.id} (ticket {row.ticket_id}) is cleanup and records a "
            f"checkout at '{row.worktree_path}', which is still there and owned by no row",
        )
        for row in cleaned_rows_with_their_checkout(session)
    ]


CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT = Invariant(
    name="cleaned_worktree_rows_leave_no_checkout",
    ticket="lg-external-harness-954",
    statement="no cleanup worktrees row records a checkout that is still on disk",
    detect=_cleaned_rows_with_their_checkout,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 16),
    prevented_by=(
        "server/tests/test_remove_checkout_refusal.py"
        "::test_a_removal_that_raises_answers_remove_raised"
    ),
    unrepaired_action=(
        "Open the directory the finding names. If it holds work, commit or move it; then remove "
        "it (`git worktree remove --force <path>`, or delete the directory). Nothing owns it, so "
        "no sweep will, and the finding clears once it is gone."
    ),
)


def _checkouts_without_their_branch(session: Session) -> list[Violation]:
    """`entered_at` is None: nothing stamps the moment a branch was deleted."""
    return [
        Violation(
            subject_id=row.id,
            ticket_id=row.ticket_id,
            entered_at=None,
            detail=f"worktree row {row.id} (ticket {row.ticket_id}) has a checkout at "
            f"'{row.worktree_path}' but its branch '{row.branch}' no longer exists",
        )
        for row in checkouts_without_their_branch(session)
    ]


CHECKOUTS_KEEP_THEIR_BRANCH = Invariant(
    name="checkouts_keep_their_branch",
    ticket="lg-external-harness-1166",
    statement="no worktrees row has a checkout on disk whose recorded branch is gone",
    detect=_checkouts_without_their_branch,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 16),
    prevented_by=(
        "server/tests/test_stage_fanout_service.py"
        "::test_a_losing_branch_survives_a_failed_worktree_removal"
    ),
    unrepaired_action=(
        "Open the checkout the finding names. If its HEAD holds commits you want, recreate the "
        "branch there (`git branch <name> HEAD`); otherwise remove the checkout. Nothing else "
        "references those commits, so the next `git gc` may take them."
    ),
)

FINISHED_TICKETS_RELEASE_LANDED_TREES = Invariant(
    name="finished_tickets_release_landed_trees",
    ticket="lg-worktrees-branches-3058",
    statement="no finished ticket keeps a worktree whose work is already on its base",
    detect=finished_trees_the_sweep_would_remove,
    repair=release_finished_trees,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 7),
    expected_because=(
        "a ticket is closed by a writer that does not release its tree (by hand, by the "
        "merge queue's Ticket: line, by a rollup), and its tree waits for the next pass"
    ),
)

FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK = Invariant(
    name="finished_tickets_hold_no_unlanded_work",
    ticket="lg-worktrees-branches-3058",
    statement="no finished ticket's worktree holds committed work its base does not",
    detect=finished_trees_holding_unlanded_work,
    repair=None,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 7),
    expected_because=(
        "a ticket is closed by hand, or as won't-do, while its branch holds work that "
        "never reached its base"
    ),
    unrepaired_action=(
        "If the work is wanted, land the branch the finding names; once its base holds the "
        "work, the next pass releases the tree. If it is not, call "
        "`loregarden_release_ticket_checkout` with the ticket's id: it removes the checkout "
        "under the premise set for discarded work, keeping any tree that still holds "
        "uncommitted changes, a commit no ref reaches, a live claimant, or a file git was "
        "told to ignore that nothing regenerates. Branch Triage's "
        "Worktrees modal is the same act for one path, and is where the kept reason is read."
    ),
)

FINISHED_TICKETS_LEAVE_NO_LANDED_BRANCH = Invariant(
    name="finished_tickets_leave_no_landed_branch",
    ticket="lg-ticket-branches-3075",
    statement="no finished ticket keeps a local branch whose work is already on its base",
    detect=finished_branches_already_landed,
    repair=delete_landed_finished_branches,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 7),
    expected_because=(
        "releasing a finished ticket's worktree keeps its branch on purpose, so a PR opened "
        "later still has the commits; the branch waits for the next pass once its work lands"
    ),
)


def _stale_ticket_checkouts(session: Session) -> list[Violation]:
    """`entered_at` is the row's `created_at`, the nearest thing it records.

    Nothing stamps the moment a ref moved out from under a checkout, and the row
    was cut before the move that left it behind — so a row created before `since`
    reads as backlog, which is what it is. A tree cut after the guard landed and
    then left behind reads as the re-entry it would be.

    The finding names the path, because that is what a person goes and looks at,
    and both tips, because the index is where the operator can see it for
    themselves (`git diff --cached <ancestor>`).
    """
    return [
        Violation(
            subject_id=stale.row.id,
            ticket_id=stale.row.ticket_id,
            entered_at=stale.row.created_at,
            detail=(
                f"the checkout at '{stale.row.worktree_path}' holds '{stale.row.branch}' with "
                f"its index at {stale.ancestor[:12]}, {stale.behind} commit(s) behind the "
                f"branch tip {stale.tip[:12]}: a move of the branch left it behind"
            ),
        )
        for stale in stale_ticket_checkouts(session)
    ]


def _align_stale_ticket_checkouts(session: Session, violations: Sequence[Violation]) -> int:
    return align_stale_checkouts(session, {v.subject_id for v in violations})


CHECKOUTS_FOLLOW_THEIR_BRANCH = Invariant(
    name="checkouts_follow_their_branch",
    ticket="lg-milestone-that-3250",
    statement=("no live worktree's index sits at an ancestor of the branch it has checked out"),
    detect=_stale_ticket_checkouts,
    repair=_align_stale_ticket_checkouts,
    reentry=InvariantReentry.DEFECT,
    # Not the day the code was written. `run_invariant` reports re-entries BEFORE
    # it repairs, and the unfixed writers keep running for the whole time this is
    # in review, so a date measured now is already inside the backlog when it
    # lands: every pre-existing row at or after `since` becomes a bug ticket
    # falsely naming this fix's own prevention test. lg-milestone-that-2831's
    # went stale three times that way (12-07, 12-08, 12-09; the backlog grew
    # 97 -> 117). The live-database census on 2026-12-11 found 0 rows in this
    # state, so there is no backlog to date against and the only risk left is
    # being short; pinned past any plausible review round. Inside the window a
    # genuine re-entry is still detected and still repaired, only reported as
    # backlog rather than escalated.
    since=date(2026, 12, 29),
    prevented_by=(
        "server/tests/test_ref_move_brings_its_checkouts_along.py"
        "::test_the_merge_turns_move_brings_the_ticket_worktree_along"
    ),
)


def _parked_without_a_row(session: Session) -> list[Violation]:
    """`entered_at` is None: nothing stamps the moment a release was cut short."""
    return [
        Violation(
            subject_id=str(path),
            ticket_id=None,
            entered_at=None,
            detail=f"'{path}' is a checkout a release parked and never deleted; no release "
            "is running for it and no worktrees row names it",
        )
        for path in parked_without_a_row(session)
    ]


def _finish_parked(session: Session, violations: Sequence[Violation]) -> int:
    # Re-detected under the park root's lock inside the finish: deleting is a
    # write, and only the parks this pass detected are taken.
    return finish_interrupted_releases(session, only=[Path(v.subject_id) for v in violations])


RELEASES_LEAVE_NO_PARKED_CHECKOUT = Invariant(
    name="releases_leave_no_parked_checkout",
    ticket="lg-workflow-integrity-3255",
    statement="no checkout stays parked in .worktrees-releasing unless a row names it in parked_at",
    detect=_parked_without_a_row,
    repair=_finish_parked,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 11),
    expected_because=(
        "a process dies between parking a checkout and deleting it; the server's boot "
        "finishes the release before it serves, but a CLI `mcp call` that dies is followed "
        "by no boot, so its park waits for this pass"
    ),
)


def _cleaned_rows_still_registered(session: Session) -> list[Violation]:
    """`entered_at` is the row's `cleaned_at`: the moment a writer said it was gone."""
    return [
        Violation(
            subject_id=row.id,
            ticket_id=row.ticket_id,
            entered_at=row.cleaned_at,
            detail=f"worktree row {row.id} (ticket {row.ticket_id}) is cleanup, its checkout "
            f"'{row.worktree_path}' is gone, and git still registers the path, which keeps "
            f"branch '{row.branch}' checked out",
        )
        for row in cleaned_rows_still_registered(session)
    ]


def _prune_registrations(session: Session, violations: Sequence[Violation]) -> int:
    # Re-detect rather than trust the list: the prune is a write.
    wanted = {v.subject_id for v in violations}
    return prune_registrations_of(
        session, [row for row in cleaned_rows_still_registered(session) if row.id in wanted]
    )


CLEANED_WORKTREE_ROWS_LEAVE_NO_REGISTRATION = Invariant(
    name="cleaned_worktree_rows_leave_no_registration",
    ticket="lg-workflow-integrity-3254",
    statement="no cleanup worktrees row's vanished checkout is still registered with git",
    detect=_cleaned_rows_still_registered,
    repair=_prune_registrations,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 11),
    prevented_by=(
        "server/tests/test_interrupted_releases.py"
        "::test_every_cleanup_writer_leaves_no_registration"
    ),
)


def _chat_checkouts_behind_their_base(session: Session) -> list[Violation]:
    """`entered_at` is the row's `created_at`: nothing stamps the moment the base moved past.

    The finding names the checkout path, which is the whole point — the refusal
    this state produces ("check out the matching revision") names no checkout, so
    a reader cannot tell the server's build from the CLI's from the tree the turn
    is running in.
    """
    return [
        Violation(
            subject_id=stale.row.id,
            ticket_id=None,
            entered_at=stale.row.created_at,
            detail=(
                f"the chat checkout at '{stale.row.worktree_path}' sits at {stale.head[:12]}, "
                f"{stale.behind} commit(s) behind origin/{stale.base} at {stale.base_tip[:12]}, "
                "with nothing of its own: nothing advances a thread's tree once it is cut"
            ),
        )
        for stale in stale_chat_checkouts(session)
    ]


def _advance_chat_checkouts(session: Session, violations: Sequence[Violation]) -> int:
    return advance_stale_chat_checkouts(session, {v.subject_id for v in violations})


CHAT_CHECKOUTS_KEEP_UP_WITH_THEIR_BASE = Invariant(
    name="chat_checkouts_keep_up_with_their_base",
    ticket="lg-carry-product-3368",
    statement=(
        "no live chat worktree holding nothing of its own sits behind the base it was cut from"
    ),
    detect=_chat_checkouts_behind_their_base,
    repair=_advance_chat_checkouts,
    reentry=InvariantReentry.DEFECT,
    # The guard runs when a thread's tree is handed back, so a tree whose thread
    # never acts again is never advanced by it and stays in the state honestly.
    # Every chat worktree alive when this lands was cut before the guard, so a
    # date measured today turns the whole backlog into bug tickets naming this
    # fix's own prevention test; pinned past any plausible review round, the same
    # reasoning as `checkouts_follow_their_branch` above.
    since=date(2026, 12, 29),
    prevented_by=(
        "server/tests/test_stale_chat_checkouts.py"
        "::test_a_reused_chat_tree_is_fast_forwarded_before_the_turn_runs"
    ),
)
