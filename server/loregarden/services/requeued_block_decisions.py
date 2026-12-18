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

The test is both halves together: the card's stage was **re-entered** after the
card was raised, **and** the ticket carries no block now. Either alone is not
enough — a re-entry before the card is what `superseded_decision_cards` owns (its
mirror image: a report raised the card after a requeue had spent it), and a ticket
with no block whose stage nothing re-entered is lg-code-knowledge-1342's case,
where a real decision held a later gate while ui-design re-ran.

A requeue is not the only thing that clears a block (lg-carry-product-3418, folded
in as AC11). `orchestration_run_start._prepare_stage_start` clears
`blocking_issues` on *every* stage start — "Starting a stage is a fresh attempt" —
and the retry unblock in `refresh_stage_retry_budget` does the same, neither
writing a requeue record. So this asks about the re-entry rather than about the
writer: all 28 clearing sites under `server/loregarden/` are enumerated and
classified by `tests/test_blocking_issues_writer_census.py` (artifact
1ee3fd1c-8912-4c54-97c7-1877292a33c1), so a 29th reddens there rather than
silently needing a 29th closer bolted onto it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    DomainEvent,
    EventType,
    InvariantReentry,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.requeue import requeued_since
from loregarden.services.stale_stage_cards import announce_closed, close_card
from loregarden.services.superseded_decision_cards import pending_block_decisions
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, col, select

_CLOSED_BECAUSE = (
    "Closed by reconcile: '{stage}' was re-entered after this was asked, which cleared "
    "the block it asks about"
)

#: The stage statuses that count as a re-entry — the stage went back into the
#: queue, so whatever put it there answered the question the card asks. DONE,
#: AWAITING and WONT_DO are deliberately out: a stage parked at its gate
#: (`_park_ticket_at_gate` clears `blocking_issues` too, "opening the gate is a
#: fresh attempt") or finished carries no block while a real decision holds a
#: later gate — the `OUTLIVES_ITS_STAGE` arm AC2 protects, and
#: lg-code-knowledge-1342's actual case. Published as a constant rather than
#: left inside a boolean expression because it is a decision, which the writer
#: census has to read and check against all 28 clearing sites, the way
#: `stale_stage_cards` publishes `STANDS_ON`.
REENTRY_STATUSES: frozenset[StageStatus] = frozenset({StageStatus.PENDING, StageStatus.RUNNING})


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


def _stage_status(session: Session, ticket: Ticket, stage_key: str) -> StageStatus | None:
    """The card's *own* stage's status, not the cursor's.

    The difference is the whole of AC2's first arm: the pass route
    (`orchestration_stage_lifecycle.advance_stage`) leaves the card's stage DONE
    and moves the cursor to the next stage, which is PENDING — so a predicate
    reading `ticket.workflow_stage_status` would call every finished stage's
    decision card re-entered.
    """
    instance = workflow_instance_for(session, ticket.id)
    if instance is None:
        return None
    _, stages = resolve_ticket_stages(session, ticket)
    if not stages:
        return None
    return parse_stage_map(instance, stages).get(stage_key)


def _re_entered_since(session: Session, ticket: Ticket, approval: Approval) -> bool:
    """True when the card's stage went back into the queue *after* the card was raised.

    The ordering is load-bearing, which is why this is not "the stage is PENDING
    or RUNNING now": a stage that blocked, was restarted, and whose new run then
    asked its own blocking question satisfies every other clause, and closing
    that card would take a decision nobody made while the person it is addressed
    to is reading it. AC11's words are "has since been".

    Three records say a stage was re-entered, and between them they cover every
    writer the census classifies `REENTERED`:

    * a requeue record of that stage (`requeue.requeue_stage`, which also closes
      the card itself — this is the backstop for the rows that were already
      pending when that writer shipped);
    * an agent run started on that stage, which is every dispatch path and so
      every caller of `_prepare_stage_start`;
    * the ticket leaving `blocked`, which is the operator's Continue — the retry
      unblock in `refresh_stage_retry_budget` sets the stage PENDING with nothing
      dispatched, so no run and no requeue records it.
    """
    if requeued_since(session, ticket, approval.stage_key, approval.created_at):
        return True
    dispatched = session.exec(
        select(AgentRun.id)
        .where(AgentRun.ticket_id == ticket.id)
        .where(AgentRun.stage_key == approval.stage_key)
        .where(col(AgentRun.created_at) > approval.created_at)
        .limit(1)
    ).first()
    if dispatched is not None:
        return True
    return (
        session.exec(
            select(DomainEvent.id)
            .where(DomainEvent.ticket_id == ticket.id)
            .where(DomainEvent.type == EventType.TICKET_STATE_CHANGED)
            .where(
                ~col(DomainEvent.payload_json).contains(f'"state": "{TicketState.BLOCKED.value}"')
            )
            .where(col(DomainEvent.created_at) > approval.created_at)
            .limit(1)
        ).first()
        is not None
    )


def _decided_by_a_re_entry(session: Session, approval: Approval) -> bool:
    """True when the card's stage was re-entered after the card, clearing its block."""
    ticket = session.get(Ticket, approval.ticket_id)
    if ticket is None:
        return False
    if not _raised_by_a_block(session, approval):
        return False
    if ticket.blocking_issues.strip() or ticket.block_kind is not None:
        return False
    if ticket.state is TicketState.BLOCKED:
        return False
    if _stage_status(session, ticket, approval.stage_key) not in REENTRY_STATUSES:
        return False
    return _re_entered_since(session, ticket, approval)


def decisions_a_requeue_already_took(session: Session) -> list[Violation]:
    """Pending decisions whose stage was re-entered after them, clearing their block."""
    return [
        Violation(
            subject_id=approval.id,
            ticket_id=approval.ticket_id,
            entered_at=approval.created_at,
            detail=(
                f"decision {approval.id} on '{approval.stage_key}' asks about a block a "
                "later re-entry of that stage already cleared"
            ),
        )
        for approval in pending_block_decisions(session)
        if _decided_by_a_re_entry(session, approval)
    ]


def close_requeued_decisions(session: Session, violations: Sequence[Violation]) -> int:
    """Close each card that still qualifies; re-checks each one."""
    closed: list[Approval] = []
    for violation in violations:
        approval = session.get(Approval, violation.subject_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            continue
        if not _decided_by_a_re_entry(session, approval):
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
        "a pending block_decision's ticket is still blocked, or nothing has re-entered its "
        "stage and cleared that block since it was asked"
    ),
    detect=decisions_a_requeue_already_took,
    repair=close_requeued_decisions,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 13),
    expected_because=(
        "re-entering a stage is one answer to the question a decision card asks, and the one "
        "writer that knows it is a requeue (requeue.requeue_stage) closes the card at once; "
        "this closes the rows that were already pending when that guard shipped, and the ones "
        "left behind by the 13 other writers that clear a block without writing a requeue"
    ),
)
