"""A plan being replaced orders nothing, and holds its ticket behind nobody.

`sibling_overlap_order` makes a ticket wait for the siblings whose files its
plan names. A plan about to be rewritten names files the next plan may not:
blob-sprite-studio-218's plan was written against 11 criteria, the ticket was
cut to 5, and the old plan's 20 files kept holding it behind four siblings.
Each replan was parked by the plan it was meant to replace, before its planner
started. Four more tickets sat the same way after an operator's answer sent
them back to planning (2026-12-23).

**When a plan is being replaced.** The stage that wrote it is open again, its
run is over, and one of:

- the ticket carries a criterion that run was not given, so its pass was not
  accepted (`spec_snapshot`);
- a person requeued that stage after the plan was attached.

An open stage alone is not enough. A plan whose exit gate failed also reopens
its stage, and that plan still stands: dropping its waits would release the
ticket, plan it again, and meet the same gate, forever. Neither is a changed
criterion alone: later stages reword criteria, and their plan is the one being
built to.

Planning writes no files, so a ticket in this state needs no order. It gets one
from the plan that replaces this one, when that is attached.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    DomainEvent,
    EventType,
    InvariantReentry,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketDependency,
)
from loregarden.models.domain.path_claim_enums import PathClaimSource
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.path_claims import ticket_claims
from loregarden.services.sibling_order_edges import ORDER_CREATED_BY
from loregarden.services.spec_snapshot import run_spec_drift
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from sqlalchemy import func
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_OPEN = frozenset({StageStatus.PENDING, StageStatus.RUNNING})
_RUN_IN_FLIGHT = frozenset({RunStatus.QUEUED, RunStatus.RUNNING})
#: `requeue_stage` actors that are a person, or a session acting for one. The
#: rest ("orchestrator", "workflow") resume a stage; they do not reject its plan.
_PERSON_ACTORS = ("human", "mcp")


def plan_is_being_replaced(session: Session, ticket: Ticket) -> bool:
    """Whether ``ticket``'s newest plan is about to be rewritten (module docstring)."""
    if ticket.workflow_stage_status not in _OPEN:
        return False
    plan = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.PLAN)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    author = session.get(AgentRun, plan.run_id) if plan and plan.run_id else None
    if plan is None or author is None or author.stage_key != ticket.workflow_stage_key:
        return False
    if author.status in _RUN_IN_FLIGHT:
        return False  # the run writing it is still going: this is the new plan
    drift = run_spec_drift(session, ticket, author)
    if drift is not None and drift.unsettles_criteria:
        return True
    return _requeued_by_a_person_since(session, ticket, plan)


def _requeued_by_a_person_since(session: Session, ticket: Ticket, plan: Artifact) -> bool:
    payload = col(DomainEvent.payload_json)
    return (
        session.exec(
            select(DomainEvent.id).where(
                DomainEvent.ticket_id == ticket.id,
                DomainEvent.type == EventType.ORCHESTRATOR_DECISION,
                col(DomainEvent.created_at) > plan.created_at,
                func.json_extract(payload, "$.decision") == OrchestratorDecision.REQUEUED.value,
                func.json_extract(payload, "$.stage_key") == ticket.workflow_stage_key,
                func.json_extract(payload, "$.actor").in_(_PERSON_ACTORS),
            )
        ).first()
        is not None
    )


def _only_a_replaced_plan_orders(session: Session, ticket: Ticket) -> bool:
    if ticket.state in CLOSED_TICKET_STATES or not plan_is_being_replaced(session, ticket):
        return False
    # A ticket that has written files shares them whatever its next plan says.
    return PathClaimSource.OBSERVED not in ticket_claims(session, ticket).claims.values()


def _order_edges(session: Session, ticket_id: str) -> list[TicketDependency]:
    return list(
        session.exec(
            select(TicketDependency).where(
                TicketDependency.ticket_id == ticket_id,
                TicketDependency.created_by == ORDER_CREATED_BY,
            )
        ).all()
    )


def tickets_held_by_a_replaced_plan(session: Session) -> list[Violation]:
    """Tickets waiting on siblings only because of a plan being rewritten."""
    waiting = session.exec(
        select(Ticket).where(
            col(Ticket.id).in_(
                select(TicketDependency.ticket_id).where(
                    TicketDependency.created_by == ORDER_CREATED_BY
                )
            )
        )
    ).all()
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=max(edge.created_at for edge in _order_edges(session, ticket.id)),
            detail=(
                f"{ticket.external_id} is being planned again but still waits on the "
                "siblings its last plan overlapped"
            ),
        )
        for ticket in waiting
        if _only_a_replaced_plan_orders(session, ticket)
    ]


def drop_replaced_plan_waits(session: Session, violations: Sequence[Violation]) -> int:
    """Remove those waits, saying so on the history; re-checks each ticket.

    Waits a person linked are not `ORDER_CREATED_BY` and stay. `HELD_TICKETS_RESUME`
    then resumes a ticket nothing else holds.
    """
    dependencies = TicketDependencyService(session)
    repaired = 0
    for violation in violations:
        ticket = session.get(Ticket, violation.subject_id)
        if ticket is None or not _only_a_replaced_plan_orders(session, ticket):
            continue
        dropped: list[str] = []
        for edge in _order_edges(session, ticket.id):
            sibling = session.get(Ticket, edge.depends_on_ticket_id)
            if dependencies.remove_dependency(edge.ticket_id, edge.depends_on_ticket_id):
                dropped.append(sibling.external_id if sibling else edge.depends_on_ticket_id)
        if not dropped:
            continue
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.DROPPED_REPLACED_PLAN_WAITS,
            stage_key=ticket.workflow_stage_key,
            reason=(
                f"{ticket.external_id} no longer waits for {', '.join(sorted(dropped))}: only "
                "its last plan overlapped them, and that plan is being replaced. The new "
                "plan orders it again if it still shares their files."
            ),
            evidence={"siblings": sorted(dropped)},
        )
        session.commit()
        repaired += 1
    return repaired


NO_TICKET_IS_HELD_BY_A_REPLACED_PLAN = Invariant(
    name="no_ticket_is_held_by_a_replaced_plan",
    ticket="blob-sprite-studio-218",
    statement="a ticket being planned again waits on no sibling for files its last plan named",
    detect=tickets_held_by_a_replaced_plan,
    repair=drop_replaced_plan_waits,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 23),
    expected_because=(
        "a person edits a ticket's criteria, or sends it back to planning, after its plan "
        "was ordered; those waits were right when they were linked"
    ),
)
