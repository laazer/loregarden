"""Invariant: a pending stage card's stage is still in the status it stands on.

Kept apart from `stale_stage_cards` (the guard), which `approval_ignore` and the
orchestrator import; the invariant machinery reaches the orchestrator, so the
guard must not import it back.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import Approval, ApprovalStatus, InvariantReentry
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.stale_stage_cards import (
    STANDS_ON,
    announce_closed,
    close_card,
    is_stale_stage_card,
)
from sqlmodel import Session, col, select


def stale_stage_cards(session: Session) -> list[Violation]:
    """Pending stage-bound cards whose stage has left what they stand on."""
    pending = session.exec(
        select(Approval).where(
            col(Approval.kind).in_(STANDS_ON),
            Approval.status == ApprovalStatus.PENDING,
            col(Approval.ticket_id).is_not(None),
            Approval.stage_key != "",
        )
    ).all()
    return [
        Violation(
            subject_id=approval.id,
            ticket_id=approval.ticket_id,
            # When it went stale is not recorded; the card itself is the bound.
            entered_at=approval.created_at,
            detail=(
                f"{approval.kind.value} {approval.id} on stage '{approval.stage_key}' "
                "outlived its stage"
            ),
        )
        for approval in pending
        if is_stale_stage_card(session, approval)
    ]


def close_stale_stage_card_violations(session: Session, violations: Sequence[Violation]) -> int:
    """Close each violation's card if it is still stale; re-checks each one."""
    closed: list[Approval] = []
    for violation in violations:
        approval = session.get(Approval, violation.subject_id)
        if approval is None or not is_stale_stage_card(session, approval):
            continue
        close_card(
            session, approval, "Closed by reconcile: its stage has moved on from what it asked"
        )
        closed.append(approval)
    if closed:
        session.commit()
        for approval in closed:
            announce_closed(session, approval)
    return len(closed)


STALE_STAGE_CARDS_ARE_CLOSED = Invariant(
    name="stale_stage_cards_are_closed",
    ticket="lg-workflow-integrity-2759",
    statement=(
        "a pending park's stage is AWAITING, a pending rework pause's stage is BLOCKED, and "
        "a pending stage handover's stage has not run yet"
    ),
    detect=stale_stage_cards,
    repair=close_stale_stage_card_violations,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 11, 22),
    expected_because=(
        "a requeue, a pass, or a ticket moved by hand takes a stage out of the status its "
        "card stands on without answering the card; the writers that know (dispatch, skip, "
        "requeue) close it at once, and this closes the rest on the next pass"
    ),
)
