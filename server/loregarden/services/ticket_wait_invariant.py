"""Every parked ticket has an open wait saying what it is waiting for.

The writers make the state unreachable: `ticket_state_service.choose` refuses
a move to parked without a wait, and every exit from parked settles it
(lg-living-map-3460). The repair is the migration's backfill again, for a
ticket parked by a build older than the guard, or by a raw write: a `person`
wait whose reason says none was recorded. A person parked it, and only a person
knows what it waits for, so the repair does not guess.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import Ticket, TicketState
from loregarden.models.domain.invariant_enums import InvariantReentry
from loregarden.models.domain.wait_tables import (
    UNRECORDED_WAIT_REASON,
    ParkWait,
    TicketWait,
    WaitKind,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.tickets.ticket_waits import start_wait
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _unwaited_parked(session: Session) -> list[Ticket]:
    open_waits = select(TicketWait.ticket_id).where(col(TicketWait.settled_at).is_(None))
    return list(
        session.exec(
            select(Ticket).where(
                Ticket.state == TicketState.PARKED, col(Ticket.id).not_in(open_waits)
            )
        ).all()
    )


def parked_tickets_without_a_wait(session: Session) -> list[Violation]:
    """Entered no later than the ticket's `updated_at`, the closest stamp it keeps.

    A ticket parked before the guard and edited after it reads as a re-entry,
    which errs towards reporting.
    """
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id} is parked with no open wait saying what it waits for",
        )
        for ticket in _unwaited_parked(session)
    ]


def record_unrecorded_waits(session: Session, violations: Sequence[Violation]) -> int:
    """Give each still-unwaited parked ticket a `person` wait saying none was recorded."""
    wanted = {violation.subject_id for violation in violations}
    repaired = [ticket for ticket in _unwaited_parked(session) if ticket.id in wanted]
    for ticket in repaired:
        start_wait(
            session,
            ticket,
            ParkWait(kind=WaitKind.PERSON, reason=UNRECORDED_WAIT_REASON),
            actor="reconcile",
        )
    if repaired:
        session.commit()
        logger.warning(
            "Recorded a not-recorded wait on %d parked ticket(s) that had none: %s",
            len(repaired),
            ", ".join(ticket.external_id for ticket in repaired[:20]),
        )
    return len(repaired)


PARKED_TICKETS_HAVE_AN_OPEN_WAIT = Invariant(
    name="parked_tickets_have_an_open_wait",
    ticket="lg-living-map-3460",
    statement="every parked ticket has an open wait saying what it is waiting for",
    detect=parked_tickets_without_a_wait,
    repair=record_unrecorded_waits,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 22),
    prevented_by=(
        "server/tests/test_ticket_waits.py::test_every_writer_refuses_to_park_without_a_wait_reason"
    ),
)
