"""Invariant: a done ticket carries no block (lg-carry-product-2918).

`db.closed_workflow_guard` clears `blocking_issues` and `block_kind` when a
done ticket is flushed; this catches a row that got past it, and repairs the
ones from before it: 12 done tickets on the live database held a block when it
landed, one of them lg-carry-product-887's "'verify' was not started: missing
diff", left behind when the operator closed it by hand over the block.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.db.closed_workflow_guard import clear_done_block
from loregarden.models.domain import InvariantReentry, Ticket, TicketState
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, or_, select

logger = logging.getLogger(__name__)


def _blocked_done_tickets(session: Session) -> list[Ticket]:
    return list(
        session.exec(
            select(Ticket)
            .where(Ticket.state == TicketState.DONE)
            .where(or_(col(Ticket.blocking_issues) != "", col(Ticket.block_kind).is_not(None)))
        ).all()
    )


def done_tickets_with_a_block(session: Session) -> list[Violation]:
    """Entered at the ticket's close: the guard clears a block on any later flush."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.resolved_at,
            detail=f"{ticket.external_id} is done and still blocked "
            f"({ticket.block_kind.value if ticket.block_kind else 'unclassified'}): "
            f"{ticket.blocking_issues[:120]}",
        )
        for ticket in _blocked_done_tickets(session)
    ]


def clear_done_blocks(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    cleared = [
        ticket
        for ticket in _blocked_done_tickets(session)
        if ticket.id in wanted and clear_done_block(ticket)
    ]
    for ticket in cleared:
        session.add(ticket)
    if cleared:
        session.commit()
        logger.warning(
            "Cleared the stale block of %d done ticket(s): %s",
            len(cleared),
            ", ".join(ticket.external_id for ticket in cleared[:20]),
        )
    return len(cleared)


DONE_TICKETS_CARRY_NO_BLOCK = Invariant(
    name="done_tickets_carry_no_block",
    ticket="lg-carry-product-2918",
    statement="no done ticket holds a blocking_issues message or a block_kind",
    detect=done_tickets_with_a_block,
    repair=clear_done_blocks,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 4),
    prevented_by=(
        "server/tests/test_closed_workflow_guard.py"
        "::test_every_writer_that_closes_a_ticket_done_clears_its_block"
    ),
)
