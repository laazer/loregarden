"""Invariant: a closed ticket holds no pending stage card (lg-carry-product-2918).

`db.closed_workflow_guard` ignores a ticket's pending parks, decisions and
operator questions on the flush that closes it; this catches a card raised
after the close (a run that outlived its ticket) or one that got past the
guard, and repairs the backlog: lg-carry-product-887's verify decision, left
pending when it was closed by hand over it, was the one on the live database
when this landed.

Stage-bound human-action cards (`closed_workflow_guard.closes_with_ticket`)
joined the guard later, so they are a second invariant with its own `since`:
lg-durable-remote-3003's readiness handover, pending after 3003 was done, is
their backlog, not a re-entry of the first guard.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.core.event_bus import event_bus
from loregarden.db.closed_workflow_guard import close_stale_card, stage_bound_human_action_clause
from loregarden.models.domain import (
    STAGE_RERUNNING_APPROVAL_KINDS,
    Approval,
    ApprovalStatus,
    EventType,
    InvariantReentry,
    Ticket,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.invariants import Invariant, Violation
from sqlalchemy import ColumnElement
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _stage_rerunning() -> ColumnElement[bool]:
    return col(Approval.kind).in_(STAGE_RERUNNING_APPROVAL_KINDS)


def _stale_cards(session: Session, which: ColumnElement[bool]) -> list[tuple[Approval, Ticket]]:
    rows = session.exec(
        select(Approval, Ticket)
        .join(Ticket, col(Ticket.id) == Approval.ticket_id)
        .where(Approval.status == ApprovalStatus.PENDING)
        .where(which)
        .where(col(Ticket.state).in_(CLOSED_TICKET_STATES))
    ).all()
    return [(approval, ticket) for approval, ticket in rows]


def _violations(session: Session, which: ColumnElement[bool]) -> list[Violation]:
    """Entered when the card and the close have both happened, whichever was later."""
    return [
        Violation(
            subject_id=approval.id,
            ticket_id=ticket.id,
            entered_at=max(approval.created_at, ticket.resolved_at or approval.created_at),
            detail=(
                f"{ticket.external_id} is {ticket.state.value} and its {approval.kind.value} "
                f"on '{approval.stage_key}' is still pending"
            ),
        )
        for approval, ticket in _stale_cards(session, which)
    ]


def _close(session: Session, which: ColumnElement[bool], violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    closed = [
        approval
        for approval, ticket in _stale_cards(session, which)
        if approval.id in wanted and close_stale_card(approval, ticket)
    ]
    if not closed:
        return 0
    for approval in closed:
        session.add(approval)
    session.commit()
    for approval in closed:
        event_bus.publish(
            session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=approval.workspace_id,
            ticket_id=approval.ticket_id,
            payload={"approval_id": approval.id, "approved": False, "ignored": True},
        )
    logger.warning(
        "Closed %d pending stage card(s) on closed tickets: %s",
        len(closed),
        ", ".join(approval.id for approval in closed[:20]),
    )
    return len(closed)


def pending_cards_on_closed_tickets(session: Session) -> list[Violation]:
    return _violations(session, _stage_rerunning())


def close_cards_on_closed_tickets(session: Session, violations: Sequence[Violation]) -> int:
    return _close(session, _stage_rerunning(), violations)


def pending_handovers_on_closed_tickets(session: Session) -> list[Violation]:
    return _violations(session, stage_bound_human_action_clause())


def close_handovers_on_closed_tickets(session: Session, violations: Sequence[Violation]) -> int:
    return _close(session, stage_bound_human_action_clause(), violations)


CLOSED_TICKETS_HOLD_NO_PENDING_CARDS = Invariant(
    name="closed_tickets_hold_no_pending_stage_cards",
    ticket="lg-carry-product-2918",
    statement="no done or wont_do ticket holds a pending park, decision or operator question",
    detect=pending_cards_on_closed_tickets,
    repair=close_cards_on_closed_tickets,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 4),
    prevented_by=(
        "server/tests/test_closed_workflow_guard.py"
        "::test_every_writer_that_closes_a_ticket_closes_its_pending_stage_cards"
    ),
)


#: `since` is the day after this guard was written (2026-12-06), so the backlog
#: it found that day (lg-durable-remote-3003's handover) is repaired as backlog.
CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS = Invariant(
    name="closed_tickets_hold_no_pending_stage_handovers",
    ticket="lg-intervention-guards-3018",
    statement="no done or wont_do ticket holds a pending human-action card bound to one of its stages",
    detect=pending_handovers_on_closed_tickets,
    repair=close_handovers_on_closed_tickets,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 7),
    prevented_by=(
        "server/tests/test_closed_workflow_guard.py"
        "::test_every_writer_that_closes_a_ticket_closes_its_stage_bound_handovers"
    ),
)
