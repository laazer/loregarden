"""A parent whose children are resolved runs its own gate, rather than waiting on a person.

A ticket that ran its own stages through review and then had tickets filed
under it owes its gate and landing: they check and land the work its own run
wrote (`parent_own_work.owed_own_stages`). Nothing started them. The rollup held
such a parent blocked for a person with "Run it (loregarden_start_orchestration)",
and a drive started on it finalised it as an aggregator instead, so the advice
re-blocked it on the spot: lg-milestone-that-1429's run on 2026-11-18 did exactly
that, and it and lg-milestone-that-1428 sat blocked three weeks
(lg-tickets-reach-2980).

The drive now runs those stages (`builtin_orchestrator`), and the rollup holds
the parent in progress. What starts the drive is this invariant: the last child
usually resolves under its own lane run, with nothing driving the parent, so the
reconcile pass requeues the parent's first owed stage and restarts its drive,
the way `capacity_block_resume` restarts a stage whose cause has cleared.
Each start is charged (`parent_gate_budget`); a parent whose drives keep ending
without running the stage is blocked for a person once the budget is spent.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from loregarden.models.domain import (
    InvariantReentry,
    OrchestrationDriver,
    OrchestrationRunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkItemType,
)
from loregarden.services.deferral_state import is_deferred
from loregarden.services.discovered_work import owned_children
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestration_recovery import (
    InterruptionResume,
    admit_resumes,
    latest_orchestration_run,
    requeue_and_plan_resume,
    schedule_interrupted_resumes,
)
from loregarden.services.parent_gate_budget import (
    block_spent,
    charge_dispatch,
    dispatch_budget,
    dispatches_charged,
)
from loregarden.services.parent_own_work import owed_own_stages
from loregarden.services.run_concurrency import find_active_orchestration_run
from loregarden.services.ticket_rollup import blocked_by_its_own_run
from loregarden.services.ticket_state_service import RESOLVED_STATES
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

DISPATCH_REASON = (
    "Its children are resolved and its own stages stopped before its gate; its gate and "
    "landing run now (lg-tickets-reach-2980)."
)

#: A stage a drive has touched: it is that drive's to finish, not this one's to start.
_TOUCHED = (StageStatus.RUNNING, StageStatus.AWAITING, StageStatus.BLOCKED)


@dataclass(frozen=True)
class OwedGate:
    ticket: Ticket
    stage_key: str
    #: When the last child resolved: when the parent began to owe its gate.
    since: datetime | None


def _resolved_children(session: Session, parent: Ticket) -> list[Ticket] | None:
    """Its owned children when every one is resolved; None when any is open or it has none."""
    children = list(session.exec(owned_children(parent.id)).all())
    if not children or any(child.state not in RESOLVED_STATES for child in children):
        return None
    return children


def _not_ours_to_restart(session: Session, ticket: Ticket) -> bool:
    """A person stopped its last drive, or an external harness was driving it.

    Starting a drive would fight the stop, or put a second driver on the
    harness's worktree (`orchestration_recovery.resume_plan`).
    """
    previous = latest_orchestration_run(session, ticket)
    return previous is not None and (
        previous.cancel_requested_at is not None
        or previous.status is OrchestrationRunStatus.CANCELLED
        or previous.driver is OrchestrationDriver.EXTERNAL_MCP
    )


def _owed_gate(session: Session, ticket: Ticket) -> OwedGate | None:
    if ticket.state_locked or ticket.landed_sha or is_deferred(ticket):
        return None
    if blocked_by_its_own_run(ticket) or ticket.workflow_stage_status in _TOUCHED:
        return None
    children = _resolved_children(session, ticket)
    if children is None:
        return None
    owed = owed_own_stages(session, ticket)
    if not owed or owed[0].status in _TOUCHED:
        return None
    if find_active_orchestration_run(session, ticket.id) is not None:
        return None
    if _not_ours_to_restart(session, ticket):
        return None
    resolved = [child.resolved_at for child in children if child.resolved_at is not None]
    return OwedGate(ticket, owed[0].key, max(resolved) if resolved else None)


def parents_owed_their_gate(session: Session) -> list[OwedGate]:
    """Every open parent whose children are resolved, whose own gate or landing is owed and
    unstarted, and that nothing is driving."""
    parent_ids = select(Ticket.parent_ticket_id).where(col(Ticket.parent_ticket_id).is_not(None))
    candidates = session.exec(
        select(Ticket).where(
            col(Ticket.id).in_(parent_ids),
            col(Ticket.state).not_in([TicketState.DONE, TicketState.WONT_DO, TicketState.PARKED]),
            Ticket.work_item_type != WorkItemType.INITIATIVE,
        )
    ).all()
    return [owed for ticket in candidates if (owed := _owed_gate(session, ticket)) is not None]


def owed_gate_violations(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=owed.ticket.id,
            ticket_id=owed.ticket.id,
            entered_at=owed.since,
            detail=(
                f"{owed.ticket.external_id}: every child is resolved, its own '{owed.stage_key}' "
                "has not run, and nothing is driving it"
            ),
        )
        for owed in parents_owed_their_gate(session)
    ]


def dispatch_owed_gates(session: Session, violations: Sequence[Violation]) -> int:
    """Requeue each parent's first owed stage and restart its drive, charging the start
    (`parent_gate_budget`); one whose budget is spent is blocked for a person instead.
    Returns how many were started or blocked."""
    wanted = {violation.subject_id for violation in violations}
    plans: list[tuple[Ticket, InterruptionResume]] = []
    held = 0
    for owed in parents_owed_their_gate(session):
        if owed.ticket.id not in wanted:
            continue
        spent = dispatches_charged(session, owed.ticket)
        if spent >= dispatch_budget(session, owed.ticket):
            # Every drive it was given ended without running the stage: a person's now.
            held += block_spent(session, owed.ticket, owed.stage_key, spent=spent)
            continue
        plan = requeue_and_plan_resume(session, owed.ticket, owed.stage_key, reason=DISPATCH_REASON)
        if plan is None:
            # Re-checked above, so only a race reaches here: a drive claimed it or a
            # person stopped it between the detector and this requeue.
            logger.warning(
                "%s owes its own '%s', but a drive was claimed or stopped meanwhile; not started",
                owed.ticket.external_id,
                owed.stage_key,
            )
            continue
        charge_dispatch(session, owed.ticket, owed.stage_key, spent=spent + 1)
        plans.append((owed.ticket, plan))
    requests, handled = admit_resumes(session, plans)
    schedule_interrupted_resumes(requests)
    if handled:
        logger.warning(
            "Started the owed gate of %d parent(s) whose children are resolved "
            "(%d started now): %s",
            len(handled),
            len(requests),
            ", ".join(handled),
        )
    return len(handled) + held


PARENTS_RUN_THEIR_OWED_GATE = Invariant(
    name="parents_with_resolved_children_run_their_owed_gate",
    ticket="lg-tickets-reach-2980",
    statement=(
        "no parent whose children are all resolved sits with its own gate or landing owed and "
        "unrun and no drive in flight: its gate is dispatched, not left to a person to start"
    ),
    detect=owed_gate_violations,
    repair=dispatch_owed_gates,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 5),
    expected_because=(
        "the last child usually resolves under its own lane run, with nothing driving the "
        "parent; this pass is what starts the parent's own gate, the way a cleared capacity "
        "wait is resumed"
    ),
)
