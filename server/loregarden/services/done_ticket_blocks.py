"""Invariants: a closed ticket carries no block (lg-carry-product-2918).

`db.closed_workflow_guard` clears a closed ticket's block when it is flushed;
these catch a row that got past it, and repair the ones from before it.

- done: 12 done tickets on the live database held a block when the guard
  landed, one of them lg-carry-product-887's "'verify' was not started: missing
  diff", left behind when the operator closed it by hand over the block.
- wont_do: `blocking_issues` holds the supersession reason there, so only a
  `block_kind` or a block's pointer to its error is stale. 4 such tickets
  carried one when this landed (lg-milestone-that-2596, lg-hive-workplace-77,
  lg-ux-enforcement-852, lg-milestone-that-1431).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import date

from loregarden.db.closed_workflow_guard import clear_closed_block, stale_block_text
from loregarden.models.domain import InvariantReentry, Ticket, TicketState
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, or_, select

logger = logging.getLogger(__name__)


def _carries_a_block(ticket: Ticket) -> bool:
    return ticket.block_kind is not None or stale_block_text(ticket)


def _blocked_tickets(session: Session, state: TicketState) -> list[Ticket]:
    candidates = session.exec(
        select(Ticket)
        .where(Ticket.state == state)
        .where(or_(col(Ticket.blocking_issues) != "", col(Ticket.block_kind).is_not(None)))
    ).all()
    return [ticket for ticket in candidates if _carries_a_block(ticket)]


def _detector(state: TicketState) -> Callable[[Session], list[Violation]]:
    def detect(session: Session) -> list[Violation]:
        """Entered at the ticket's close: the guard clears a block on any later flush."""
        return [
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=ticket.resolved_at,
                detail=f"{ticket.external_id} is {state.value} and still blocked "
                f"({ticket.block_kind.value if ticket.block_kind else 'unclassified'}): "
                f"{ticket.blocking_issues[:120]}",
            )
            for ticket in _blocked_tickets(session, state)
        ]

    return detect


def _repairer(state: TicketState) -> Callable[[Session, Sequence[Violation]], int]:
    def repair(session: Session, violations: Sequence[Violation]) -> int:
        wanted = {v.subject_id for v in violations}
        cleared = [
            ticket
            for ticket in _blocked_tickets(session, state)
            if ticket.id in wanted and clear_closed_block(ticket)
        ]
        for ticket in cleared:
            session.add(ticket)
        if cleared:
            session.commit()
            logger.warning(
                "Cleared the stale block of %d %s ticket(s): %s",
                len(cleared),
                state.value,
                ", ".join(ticket.external_id for ticket in cleared[:20]),
            )
        return len(cleared)

    return repair


done_tickets_with_a_block = _detector(TicketState.DONE)
clear_done_blocks = _repairer(TicketState.DONE)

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

WONT_DO_TICKETS_CARRY_NO_BLOCK = Invariant(
    name="wont_do_tickets_carry_no_block",
    ticket="lg-carry-product-2918",
    statement="no wont_do ticket holds a block_kind or a block's pointer to its error",
    detect=_detector(TicketState.WONT_DO),
    repair=_repairer(TicketState.WONT_DO),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 4),
    prevented_by=(
        "server/tests/test_closed_workflow_guard.py"
        "::test_every_writer_that_closes_a_ticket_wont_do_clears_its_block_and_keeps_its_reason"
    ),
)
