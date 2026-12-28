"""No ticket is blocked because its own staged rename broke the commit after it.

`_add_and_commit` names every dirty path to `git add`, and `git add` of a
pathspec matching nothing is fatal. A path the stage renamed or `git rm`-ed is
dirty, absent from disk, and absent from the index — so every automated commit
in the repository refused it, and the ticket blocked with git's bare message.
`lg-carry-product-3279` sat in exactly that state with its whole change staged
and uncommitted, after its implement stage renamed a gate script
(lg-carry-product-3305).

Report-only: the work is safe (staged in the ticket's worktree, nothing lost)
but only a requeue gives the stage another run, and a requeue is a decision with
a reason on it — `requeue_stage` refuses one without. The reconciler must not
spend a ticket's dispatch budget on its own.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import InvariantReentry, Ticket, TicketState
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, select

#: git's own words when `git add` is handed a path it can match nowhere.
UNMATCHED_PATHSPEC = "did not match any files"


def blocks_from_an_unmatched_pathspec(session: Session) -> list[Violation]:
    """Blocked tickets whose reason is git refusing a pathspec it could not match.

    `entered_at` is the ticket's last update, the nearest record of when the
    block was written — the same reading `block_reasons_name_a_cause` takes.
    """
    blocked = session.exec(
        select(Ticket).where(Ticket.state == TicketState.BLOCKED, Ticket.blocking_issues != "")
    ).all()
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=(
                f"{ticket.external_id} is blocked by git refusing a pathspec it could not "
                f"match: {ticket.blocking_issues[:120]!r}"
            ),
        )
        for ticket in blocked
        if UNMATCHED_PATHSPEC in ticket.blocking_issues
    ]


NO_COMMIT_IS_REFUSED_FOR_A_PATH_GIT_CANNOT_MATCH = Invariant(
    name="no_block_names_a_pathspec_git_could_not_match",
    ticket="lg-carry-product-3305",
    statement="no ticket is blocked by an automated commit naming a path git cannot match",
    detect=blocks_from_an_unmatched_pathspec,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 13),
    prevented_by=(
        "server/tests/test_commit_staged_removals.py::test_a_staged_rename_commits_both_halves"
    ),
    unrepaired_action=(
        "The stage's work is staged in its worktree and nothing is lost: requeue the "
        "stage with the reason, and the commit now records the removal"
    ),
)
