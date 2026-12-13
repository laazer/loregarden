"""Invariant: no pending decision card asks about a block a requeue already cleared.

A `BLOCK_DECISION` asks a person whether to clear a block, and
`requeue.requeue_stage` is one way that question gets answered — by clearing it.
Until lg-carry-product-3304 nothing closed the card afterwards: a decision
outlives its stage's status on purpose (`stale_stage_cards.OUTLIVES_ITS_STAGE`),
so "the stage moved on" is not the test, and the requeue left the card pending.
Observed live on 2026-12-13: lg-carry-product-2917 and lg-carry-product-898 were
both requeued at 10:5xZ, both read `in_progress` at `implement` with
`blocking_issues` empty, and `GET /api/inbox/approvals` still listed a "Decision
needed — …" card for each.

The test is both halves together: the card's stage was requeued *after* the card
was raised, **and** the ticket carries no block now. Either alone is not enough —
a requeue before the card is what `superseded_decision_cards` owns (its mirror
image: a report raised the card after a requeue had spent it), and a ticket with
no block whose stage no requeue named is lg-code-knowledge-1342's case, where a
real decision held a later gate while ui-design re-ran.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    Approval,
    ApprovalStatus,
    DomainEvent,
    EventType,
    InvariantReentry,
    OrchestratorDecision,
    Ticket,
    TicketState,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.requeue import requeued_since
from loregarden.services.stale_stage_cards import announce_closed, close_card
from loregarden.services.superseded_decision_cards import pending_block_decisions
from sqlmodel import Session, col, select

_CLOSED_BECAUSE = (
    "Closed by reconcile: '{stage}' was requeued after this was asked, which cleared "
    "the block it asks about"
)


def _raised_by_a_block(session: Session, approval: Approval) -> bool:
    """True when a block on the card's stage was classified at or before the card.

    `block_classification.classify_and_record` records `CLASSIFIED_BLOCK` and
    then raises the card, so this is what says the card is about a block at all
    — rather than a decision a stage asked for with nothing blocked, which is
    the card `OUTLIVES_ITS_STAGE` protects.
    """
    return (
        session.exec(
            select(DomainEvent.id)
            .where(DomainEvent.ticket_id == approval.ticket_id)
            .where(DomainEvent.type == EventType.ORCHESTRATOR_DECISION)
            .where(col(DomainEvent.payload_json).contains(OrchestratorDecision.CLASSIFIED_BLOCK))
            .where(col(DomainEvent.payload_json).contains(f'"stage_key": "{approval.stage_key}"'))
            .where(col(DomainEvent.created_at) <= approval.created_at)
            .limit(1)
        ).first()
        is not None
    )


def _superseded_by_a_requeue(session: Session, approval: Approval) -> bool:
    """True when a requeue of the card's stage, later than the card, cleared its block."""
    ticket = session.get(Ticket, approval.ticket_id)
    if ticket is None:
        return False
    if not _raised_by_a_block(session, approval):
        return False
    if ticket.blocking_issues.strip() or ticket.block_kind is not None:
        return False
    if ticket.state is TicketState.BLOCKED:
        return False
    return requeued_since(session, ticket, approval.stage_key, approval.created_at)


def decisions_a_requeue_already_took(session: Session) -> list[Violation]:
    """Pending decisions whose stage a later requeue cleared the block of."""
    return [
        Violation(
            subject_id=approval.id,
            ticket_id=approval.ticket_id,
            entered_at=approval.created_at,
            detail=(
                f"decision {approval.id} on '{approval.stage_key}' asks about a block a "
                "later requeue of that stage already cleared"
            ),
        )
        for approval in pending_block_decisions(session)
        if _superseded_by_a_requeue(session, approval)
    ]


def close_requeued_decisions(session: Session, violations: Sequence[Violation]) -> int:
    """Close each card that still qualifies; re-checks each one."""
    closed: list[Approval] = []
    for violation in violations:
        approval = session.get(Approval, violation.subject_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            continue
        if not _superseded_by_a_requeue(session, approval):
            continue
        close_card(session, approval, _CLOSED_BECAUSE.format(stage=approval.stage_key))
        closed.append(approval)
    if closed:
        session.commit()
        for approval in closed:
            announce_closed(session, approval)
    return len(closed)


REQUEUED_BLOCKS_LEAVE_NO_DECISION_CARD = Invariant(
    name="requeued_blocks_leave_no_decision_card",
    ticket="lg-carry-product-3304",
    statement=(
        "a pending block_decision's ticket is still blocked, or no requeue of its stage "
        "has cleared that block since it was asked"
    ),
    detect=decisions_a_requeue_already_took,
    repair=close_requeued_decisions,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 13),
    expected_because=(
        "a requeue is one answer to the question a decision card asks, and the writer that "
        "knows it (requeue.requeue_stage) closes the card at once; this closes the rows that "
        "were already pending when that guard shipped, and any a future writer leaves behind"
    ),
)
