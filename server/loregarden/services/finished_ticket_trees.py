"""Invariants: a finished ticket's worktree goes once its work is on base (lg-worktrees-branches-3058).

The startup sweep (`worktree_lifecycle.reconcile_worktrees`) is the only pass
that retires a finished ticket's checkout once the ticket is closed, and it
runs only at boot. It also needed a landing record to retire anything. Most
ways of finishing a ticket write none: closing it by hand, the merge queue
closing the ticket a PR's `Ticket:` line names, a rollup. Measured on the live
database 2026-12-07, 504 of 1,111 done tickets had no `landed_sha`. Their trees
were kept as NO_RECEIPT and reported only in a startup WARNING. A cleanup that
day removed 26 such trees by hand. Of the 103 done-ticket branches it deleted,
102 were already in `main` by content.

`worktree_receipt` now also accepts the content proof. These are the
detectors and the repair of the two invariants registered for the rest, in
`worktree_invariants`:

- `finished_tickets_release_landed_trees` releases, between boots, a finished
  ticket's tree the sweep would remove. It goes through
  `release_ticket_worktree`, so every premise is read again at removal time.
- `finished_tickets_hold_no_unlanded_work` reports a finished ticket whose tree
  holds committed work its base does not. Only a person can tell landing it
  from discarding it.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    RunStatus,
    Ticket,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.canary_guard import canary_run_for
from loregarden.services.invariants import Violation
from loregarden.services.runs.run_concurrency import ACTIVE_ORCHESTRATION_STATUSES
from loregarden.services.worktree_lifecycle import (
    KeepReason,
    ReleaseAnswer,
    finished_tree_keep_reason,
    release_ticket_worktree,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The keep reasons that mean "this tree holds work its base does not".
_UNLANDED = (KeepReason.NO_RECEIPT, KeepReason.RECEIPT_DOES_NOT_COVER)


@dataclass(frozen=True)
class _FinishedTree:
    ticket: Ticket
    worktree: Worktree
    reason: KeepReason | None


def ticket_is_driven(session: Session, ticket: Ticket) -> bool:
    """Whether anything is still working on the ticket, whatever its state says.

    A ticket's state is derived and has been wrong before. That is why the
    sweep only deletes at boot. Between boots, a tree something is still
    running in is left to the next boot.
    """
    orchestrating = session.exec(
        select(OrchestrationRun.id).where(
            OrchestrationRun.ticket_id == ticket.id,
            col(OrchestrationRun.status).in_(ACTIVE_ORCHESTRATION_STATUSES),
        )
    ).first()
    running = session.exec(
        select(AgentRun.id).where(
            AgentRun.ticket_id == ticket.id,
            col(AgentRun.status).in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
    ).first()
    return orchestrating is not None or running is not None


def _finished_trees(session: Session) -> list[_FinishedTree]:
    """Every live checkout a finished, idle, non-canary ticket still owns, with its keep reason.

    A checkout already gone from disk is not here: `reconcile_worktrees` settles
    that row, and there is nothing to keep or release.
    """
    # Each tree costs one keep-reason read (several git processes) per detector,
    # and both detectors read it: 14 such trees on the live database 2026-12-07.
    # ceiling: 100 trees — upgrade: memoise the keep reason per (row, tips)
    rows = session.exec(
        select(Ticket, Worktree)
        .join(Worktree, col(Worktree.ticket_id) == col(Ticket.id))
        .where(
            Worktree.state == WorktreeState.ACTIVE,
            col(Worktree.chat_session_id).is_(None),
            col(Ticket.state).in_(CLOSED_TICKET_STATES),
        )
    ).all()
    found: list[_FinishedTree] = []
    for ticket, worktree in rows:
        if not worktree.worktree_path or not Path(worktree.worktree_path).is_dir():
            continue
        # A nightly canary lands nothing; its settle removes the tree whole.
        if canary_run_for(session, ticket) is not None or ticket_is_driven(session, ticket):
            continue
        found.append(_FinishedTree(ticket, worktree, finished_tree_keep_reason(session, worktree)))
    return found


def finished_trees_the_sweep_would_remove(session: Session) -> list[Violation]:
    """Entered at the ticket's close: it could have gone then."""
    return [
        Violation(
            subject_id=tree.worktree.id,
            ticket_id=tree.ticket.id,
            entered_at=tree.ticket.resolved_at,
            detail=f"{tree.ticket.external_id} is {tree.ticket.state.value} and its work is on "
            f"base, but {tree.worktree.worktree_path} is still on disk",
        )
        for tree in _finished_trees(session)
        if tree.reason is None
    ]


def release_finished_trees(session: Session, violations: Sequence[Violation]) -> int:
    """Release exactly the trees this pass detected, reading every premise again.

    `release_ticket_worktree` goes through `retire_worktree`, which refuses a
    tree that gained uncommitted work or a live claimant since the detector
    looked, and records why on the row.
    """
    wanted = {v.subject_id for v in violations}
    released: list[str] = []
    for tree in _finished_trees(session):
        if tree.worktree.id not in wanted or tree.reason is not None:
            continue
        # The NAMED member, never the answer's truth value: a refusal and a
        # parked removal both leave the checkout on disk, and counting either
        # as a release is what "Released N" used to report.
        release = release_ticket_worktree(session, tree.ticket)
        if release.answer is ReleaseAnswer.REMOVED:
            released.append(tree.ticket.external_id)
    if released:
        logger.warning(
            "Released %d finished ticket worktree(s) whose work is on base: %s",
            len(released),
            ", ".join(released[:20]),
        )
    return len(released)


def finished_trees_holding_unlanded_work(session: Session) -> list[Violation]:
    """Entered at the ticket's close: the work was off base when it closed."""
    return [
        Violation(
            subject_id=tree.worktree.id,
            ticket_id=tree.ticket.id,
            entered_at=tree.ticket.resolved_at,
            detail=f"{tree.ticket.external_id} is {tree.ticket.state.value}, but "
            f"{tree.worktree.branch or 'its branch'} holds commits its base does not "
            f"({tree.worktree.worktree_path})",
        )
        for tree in _finished_trees(session)
        if tree.reason in _UNLANDED
    ]
