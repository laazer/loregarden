"""A ticket whose gate was rejected is running its rework, or parked for a person.

`rejected_gate_park` parks one as it is rejected. This finds the rest: tickets
rejected before that existed (two on the live database on 2026-12-23, idle for
a month), and one whose own drive was live at the rejection and then ended
without starting the rework. The repair parks; it never starts the work.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    QueuedRun,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.invariant_enums import InvariantReentry
from loregarden.models.domain.wait_tables import TicketWait
from loregarden.services.dependency_hold import ran_since
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.queue_history import LIVE_STATUSES
from loregarden.services.rejected_gate_park import park_for_rework
from loregarden.services.runs.run_concurrency import find_active_orchestration_run
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The kinds whose rejection routes the work back for another round.
_REJECTABLE_KINDS = (ApprovalKind.WORKFLOW_GATE, ApprovalKind.REWORK_PAUSE)


def _latest_answer(session: Session, ticket_id: str) -> Approval | None:
    return session.exec(
        select(Approval)
        .where(
            Approval.ticket_id == ticket_id,
            col(Approval.kind).in_(_REJECTABLE_KINDS),
            col(Approval.resolved_at).is_not(None),
        )
        .order_by(col(Approval.resolved_at).desc())
    ).first()


def _picked_up(session: Session, ticket: Ticket, rejection: Approval) -> bool:
    """Whether anything has happened, or is about to, since the rejection.

    A wait recorded since counts: the ticket was parked for this rejection and
    a person moved it out, which is not to be undone.
    """
    if rejection.resolved_at is None:
        return True
    if ran_since(session, ticket.id, rejection.resolved_at):
        return True
    if find_active_orchestration_run(session, ticket.id) is not None:
        return True
    queued = session.exec(
        select(QueuedRun.id).where(
            QueuedRun.ticket_id == ticket.id, col(QueuedRun.status).in_(LIVE_STATUSES)
        )
    ).first()
    waited = session.exec(
        select(TicketWait.id).where(
            TicketWait.ticket_id == ticket.id, TicketWait.created_at >= rejection.resolved_at
        )
    ).first()
    return queued is not None or waited is not None


def _unparked_rejections(session: Session) -> list[tuple[Ticket, Approval]]:
    rejected = select(Approval.ticket_id).where(
        Approval.status == ApprovalStatus.REJECTED, col(Approval.kind).in_(_REJECTABLE_KINDS)
    )
    candidates = session.exec(
        select(Ticket).where(
            Ticket.state == TicketState.IN_PROGRESS,
            col(Ticket.state_locked).is_(False),
            Ticket.workflow_stage_status == StageStatus.PENDING,
            col(Ticket.id).in_(rejected),
        )
    ).all()
    found = []
    for ticket in candidates:
        latest = _latest_answer(session, ticket.id)
        if latest is None or latest.status is not ApprovalStatus.REJECTED:
            continue
        if not _picked_up(session, ticket, latest):
            found.append((ticket, latest))
    return found


def rejected_gates_left_idle(session: Session) -> list[Violation]:
    """Tickets a rejection sent back that nothing runs and nothing says are waiting."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=approval.resolved_at,
            detail=(
                f"{ticket.external_id} was sent back from '{approval.stage_key}', nothing has "
                "run since, and it is not parked"
            ),
        )
        for ticket, approval in _unparked_rejections(session)
    ]


def park_idle_rejections(session: Session, violations: Sequence[Violation]) -> int:
    """Park each one still idle. The rework is started by a person, never here."""
    wanted = {violation.subject_id for violation in violations}
    parked = [
        ticket.external_id
        for ticket, approval in _unparked_rejections(session)
        if ticket.id in wanted and park_for_rework(session, ticket, approval)
    ]
    if parked:
        logger.warning(
            "Parked %d ticket(s) whose gate was rejected and rework never started: %s",
            len(parked),
            ", ".join(parked[:20]),
        )
    return len(parked)


REJECTED_GATES_WAIT_ON_A_PERSON = Invariant(
    name="rejected_gates_wait_on_a_person",
    ticket="lg-milestone-that-2799",
    statement="a ticket whose gate was rejected is running its rework or parked for a person",
    detect=rejected_gates_left_idle,
    repair=park_idle_rejections,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 23),
    expected_because=(
        "a rejection under a live orchestration leaves the rework to that drive, which can "
        "end without starting it"
    ),
)
