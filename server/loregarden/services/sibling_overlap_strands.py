"""Detector: a ticket blocked because its Wait on an overlapping sibling was refused.

Kept apart from `sibling_overlap_resolution` (the guard), which the approval
resolver imports: the invariant registry reaches the orchestrator, so the guard
must not import it back.
"""

from __future__ import annotations

from loregarden.models.domain import Ticket
from loregarden.services.invariants import Violation
from loregarden.services.sibling_overlap_resolution import WAIT_REFUSED_PREFIX
from sqlmodel import Session, col, select


def tickets_stranded_by_a_refused_overlap_wait(session: Session) -> list[Violation]:
    """Tickets whose block is a refused sibling-overlap Wait.

    The only refusal was a sibling already waiting for the ticket, and
    `wait_for_siblings` now lets the ticket go first in that case, so a ticket
    blocked this way means the guard missed one. The sibling it names waits for
    it to land and will not start while it stays blocked. Entered at the
    ticket's `updated_at`, the only time the block records; a backlog ticket
    edited later reads as a re-entry, which errs towards reporting.
    """
    blocked = session.exec(
        select(Ticket).where(col(Ticket.blocking_issues).startswith(WAIT_REFUSED_PREFIX))
    ).all()
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id} is blocked on {ticket.blocking_issues}",
        )
        for ticket in blocked
    ]
