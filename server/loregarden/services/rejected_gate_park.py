"""A rejected gate parks its ticket: the rework waits on a person.

Rejecting routes the ticket back and starts nothing, on purpose: the operator
may add guidance before anything spends tokens on the rework
(`ApprovalService._resume_orchestration`). Nothing then said the ticket was
waiting on them. It read `in_progress` with no run, the same as most of the
board, and blob-core-absorption-155 sat that way for a month. Parked is the
state that already means "a person owes this", so the Waiting page and Home
list it with what to do next, and any start takes it back out
(`ticket_state_service.start_work`).

A ticket whose own orchestration is still live is left alone: that drive picks
the rework up itself. If it ends without doing so,
`rejected_gate_invariant` parks it.
"""

from __future__ import annotations

from loregarden.models.domain import (
    Approval,
    Ticket,
    TicketState,
)
from loregarden.models.domain.wait_tables import ParkWait, WaitKind
from loregarden.services.runs.run_concurrency import find_active_orchestration_run
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tickets.ticket_waits import open_wait
from sqlmodel import Session

#: Who a rejection's wait is recorded as created by. `dependency_release` reads
#: it: prerequisites landing must not start rework a person has not asked for.
GATE_REJECT_ACTOR = "gate-reject"

_REASON_CHARS = 200


def _wait_reason(ticket: Ticket, approval: Approval) -> str:
    """What the Waiting page prints: the next step first, then what was asked for."""
    said = next((line.strip() for line in ticket.blocking_issues.splitlines() if line.strip()), "")
    if len(said) > _REASON_CHARS:
        said = f"{said[:_REASON_CHARS].rstrip()}…"
    step = (
        f"'{approval.stage_key}' was sent back. Press Continue Run to start the rework at "
        f"'{ticket.workflow_stage_key}'."
    )
    return f"{step} Asked for: {said}" if said else step


def park_for_rework(session: Session, ticket: Ticket, approval: Approval) -> bool:
    """Park a ticket its rejected gate just routed back. True when it did.

    Commits, with whatever the caller has pending: the route and the park are
    one decision. A ticket the rejection blocked in place already says it needs
    someone, and one with a live drive of its own has something to run it.
    """
    if ticket.state not in (TicketState.BACKLOG, TicketState.IN_PROGRESS):
        return False
    if find_active_orchestration_run(session, ticket.id) is not None:
        return False
    return choose(
        session,
        ticket,
        TicketState.PARKED,
        actor=GATE_REJECT_ACTOR,
        wait=ParkWait(kind=WaitKind.PERSON, reason=_wait_reason(ticket, approval)),
    )


def waits_on_rework(session: Session, ticket: Ticket) -> bool:
    """Whether a parked ticket's open wait is a rejected gate's."""
    wait = open_wait(session, ticket.id)
    return wait is not None and wait.created_by == GATE_REJECT_ACTOR
