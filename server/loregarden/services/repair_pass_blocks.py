"""The invariant that catches a block outliving the repair turn that cleared it.

The control plane arms the repair turn itself (`block_repair.offer_repair`), so
a clean pass from that turn is its own evidence that the block is gone, and
`repair_pass_clearing.clear_what_the_block_left` is what finishes settling it.
This is the re-entry half: what to report if a block survives such a pass anyway.

That clearing runs only behind `record_repair_outcome` returning
True, which is where the pass is judged. Two shapes used to get past that gate
and must not: a `pass` naming unmet criteria, and a `pass` carrying a
`blocked_kind`.

The detector is the re-entry half, and its discriminator is the thing to get
right. Gating on the `Stage blocked — <stage>` artifact being older than the
repair run's `finished_at` — which the plan and the ui-design stage both
prescribed — names 3 false positives of 5 over the live database, each for a
reason an artifact title cannot see: a block written 13ms *before* the decision
it should follow (same settlement: the commit-hook failure writes the block and
the repair arm still ran after it), a re-block filed under `Land verification —
failed`, and a block short enough to be stored inline with no artifact at all.
So it is keyed on the `classified_block` orchestrator decision, which
`block_classification.record_block` writes and `test_block_settlement` forces
every block path through. Over the live database on 2026-12-18 it names zero of
119 candidates, 5 of which carry a `repaired` decision — which is AC1's
`existing` job discharged by a read-only count rather than a migration.

Report-only on purpose. A repair would have to clear `blocking_issues`, making
this the 29th writer of a field whose 28 the census pins, and it would race the
fresh re-block the discriminator exists to tell apart; the state is now
unreachable through the one settlement site, so what is left is to say so if it
is reached anyway.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from loregarden.models.domain import (
    DomainEvent,
    EventType,
    InvariantReentry,
    OrchestratorDecision,
    Ticket,
    TicketState,
)
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, or_, select


def _decisions_on(session: Session, ticket: Ticket, decision: OrchestratorDecision) -> list[tuple]:
    """``(stage_key, created_at)`` for each ``decision`` recorded on ``ticket``.

    `DomainEvent.type` is stored as ``OrchestratorDecision``; a query spelling
    it ``orchestrator_decision`` returns zero rows silently, which reads exactly
    like a clean database. The stage key is read out of the payload rather than
    matched in SQL, so a stage whose name is a substring of another's cannot
    answer for it.
    """
    events = session.exec(
        select(DomainEvent)
        .where(DomainEvent.ticket_id == ticket.id)
        .where(DomainEvent.type == EventType.ORCHESTRATOR_DECISION)
        .where(col(DomainEvent.payload_json).contains(decision.value))
    ).all()
    found: list[tuple[str, datetime]] = []
    for event in events:
        payload = json.loads(event.payload_json or "{}")
        if payload.get("decision") == decision.value:
            found.append((payload.get("stage_key") or "", event.created_at))
    return found


def _carries_a_block(ticket: Ticket) -> bool:
    """Any of the three readings of a block, not all three.

    They go out of step — that is the whole defect — so a detector that ANDs
    them names nothing on a ticket whose state was derived back to in_progress
    while its block text stayed, which is the live shape.
    """
    return (
        ticket.state is TicketState.BLOCKED
        or bool(ticket.blocking_issues.strip())
        or ticket.block_kind is not None
    )


def _outlived_a_passing_repair(session: Session, ticket: Ticket) -> datetime | None:
    """When the repair that this ticket's block outlived passed, or None.

    The repair must have passed on the stage the ticket is parked at now: one on
    a stage it has since left says nothing about the block in front of it. A
    candidate at no stage at all (`workflow_stage_key` defaults to `""`) has no
    stage a repair could have passed on, so there is nothing here to settle.

    A later `classified_block` on that same stage is a fresh re-block and
    excuses it — both instances this ticket was filed over are that, seconds
    after the pass. A re-block of some *other* stage excuses nothing. Compared
    strictly later: two decisions stamped in the same microsecond would have to
    come from one settlement, and the settlement whose block precedes its own
    repaired decision is the one false positive the artifact-title predicate
    produced.
    """
    if not ticket.workflow_stage_key:
        return None
    repaired = [
        at
        for stage_key, at in _decisions_on(session, ticket, OrchestratorDecision.REPAIRED)
        if stage_key == ticket.workflow_stage_key
    ]
    if not repaired:
        return None
    passed_at = max(repaired)
    re_blocked = any(
        stage_key == ticket.workflow_stage_key and at > passed_at
        for stage_key, at in _decisions_on(session, ticket, OrchestratorDecision.CLASSIFIED_BLOCK)
    )
    return None if re_blocked else passed_at


def blocks_that_outlived_a_passing_repair(session: Session) -> list[Violation]:
    """Every ticket carrying a block behind a passing repair of its cursor stage.

    `entered_at` is when the repair passed: that is the moment the block should
    have stopped existing, so a violation is backlog or re-entry by the same
    clock the guard landed on.
    """
    candidates = session.exec(
        select(Ticket).where(
            or_(
                Ticket.state == TicketState.BLOCKED,
                col(Ticket.blocking_issues) != "",
                col(Ticket.block_kind).is_not(None),
            )
        )
    ).all()
    violations: list[Violation] = []
    for ticket in candidates:
        if not _carries_a_block(ticket):
            continue
        passed_at = _outlived_a_passing_repair(session, ticket)
        if passed_at is None:
            continue
        violations.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=passed_at,
                detail=(
                    f"{ticket.external_id or ticket.id} still carries a block on "
                    f"'{ticket.workflow_stage_key}' behind a repair turn that passed there, "
                    "with no later block classified on that stage"
                ),
            )
        )
    return violations


NO_BLOCK_OUTLIVES_A_PASSING_REPAIR = Invariant(
    name="no_block_outlives_a_passing_repair",
    ticket="lg-carry-product-3308",
    statement=(
        "no ticket carries a block on the stage a repair turn passed on, unless a later block "
        "was classified on that same stage"
    ),
    detect=blocks_that_outlived_a_passing_repair,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 18),
    prevented_by=(
        "server/tests/test_block_repair_clears_the_block.py"
        "::test_a_passing_repair_leaves_the_ticket_carrying_no_block"
    ),
    unrepaired_action=(
        "read the stage's history: if the block is a fresh refusal that recorded no "
        "classified_block, fix that writer; otherwise requeue the stage "
        "(loregarden_requeue_ticket), which clears the block the pass should have"
    ),
    clears_resolved=True,
)
