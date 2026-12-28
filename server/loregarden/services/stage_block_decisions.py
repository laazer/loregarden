"""Whether one stage has a block still waiting to be answered.

Read by two parties that cannot import each other. `block_repair` asks it
before accepting a repair turn's pass as the settlement of a block (C10), and
`repair_pass_blocks` asks it to tell a stale block from a fresh re-block; that
second module imports `services.invariants`, which reaches `OrchestrationService`
and so `runs.run_completion`, which `block_repair` is imported by. This module
imports models and sqlmodel and nothing else, so either side can have it.

Keyed on the `classified_block` orchestrator decision rather than on the
`Stage blocked — <stage>` artifact. The artifact title says how a block was
filed, not that there is one: over the live database on 2026-12-18 the title
predicate named 3 false positives of 5, each for a reason a title cannot see — a
block written 13ms *before* the decision it should follow, a re-block filed as
`Land verification — failed`, and a block short enough to be stored inline with
no artifact at all. `block_classification.record_block` writes the decision on
every one of those paths, and `test_block_settlement` forces every block writer
through it.
"""

from __future__ import annotations

import json
from datetime import datetime

from loregarden.models.domain import DomainEvent, EventType, OrchestratorDecision, Ticket
from sqlmodel import Session, col, select


def decisions_on(
    session: Session, ticket: Ticket, decision: OrchestratorDecision
) -> list[tuple[str, datetime]]:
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


def _newest_on(
    session: Session, ticket: Ticket, decision: OrchestratorDecision, stage_key: str
) -> datetime | None:
    stamps = [at for key, at in decisions_on(session, ticket, decision) if key == stage_key]
    return max(stamps) if stamps else None


def stage_has_an_outstanding_block(session: Session, ticket: Ticket, stage_key: str) -> bool:
    """Whether ``stage_key`` carries a classified block nothing has settled yet.

    *Outstanding*, not *ever carried one*: a stage that was blocked, repaired
    and re-armed is an ordinary sequence — the landing resolver spends up to
    `max_conflict_resolve_attempts` turns on one — and the second of those turns
    is answering nothing. So the newest `classified_block` on the stage must be
    newer than the newest `repaired` on the same stage.

    A stage key of ``""`` is no stage, and nothing was asked of it.

    Read on the stage the run finished, never on the ticket: `block_kind` and
    `blocking_issues` are ticket-level and `ticket_rollup.reconcile_parent`
    writes both for a reason that is no stage's block — a parent held open by a
    blocked child carries `BlockKind.TICKETS` and a `Blocked under it:` note
    with no `classified_block` on its cursor stage at all.
    """
    if not stage_key:
        return False
    blocked_at = _newest_on(session, ticket, OrchestratorDecision.CLASSIFIED_BLOCK, stage_key)
    if blocked_at is None:
        return False
    settled_at = _newest_on(session, ticket, OrchestratorDecision.REPAIRED, stage_key)
    # Not `>=`: two decisions stamped in the same microsecond come from one
    # settlement, and a block that did not outlive its own repair is answered.
    return settled_at is None or blocked_at > settled_at
