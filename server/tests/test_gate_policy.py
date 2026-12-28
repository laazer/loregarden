"""Whether a gate needs a person follows the ticket's risk, never how it was dispatched.

lg-tickets-reach-2981: in the 30 days to 2026-12-05 a person approved 31 agent
stages' "may it proceed" gates (and rejected none) that an initiative autopilot
or an `auto_approve` run would have signed on another ticket. `signer_for_gate`
now answers from the gate and the ticket alone; the run mode only names who
recorded the sign-off. Each case here runs the same ticket through the same gate
under every dispatch and demands one answer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from loregarden.models.domain import (
    Approval,
    InitiativePlan,
    OrchestrationRun,
    OrchestratorDecision,
    Ticket,
    WorkflowStageDef,
)
from loregarden.services.autopilot_sign_off import (
    GateSignerKind,
    autopilot_may_sign_off,
    signer_for_gate,
)
from loregarden.services.gates.gate_approvals import create_workflow_gate_approval
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from sqlmodel import Session
from tests.test_autopilot_sign_off import (
    BREAK_TESTS,
    RELEASE_CALL,
    _dispatched_by_autopilot,
    world_fixture,  # noqa: F401 - the fixture these cases run on
)

World = tuple[Ticket, InitiativePlan, OrchestrationRun]


@dataclass(frozen=True)
class Dispatch:
    """One way the same ticket reaches the gate."""

    name: str
    arrange: Callable[[Session, World], OrchestrationRun | None]
    records_as: GateSignerKind


def _standalone(_session: Session, _world: World) -> OrchestrationRun | None:
    return None


def _builtin(_session: Session, world: World) -> OrchestrationRun | None:
    return world[2]


def _builtin_auto_approve(session: Session, world: World) -> OrchestrationRun | None:
    orch = world[2]
    orch.auto_approve = True
    session.add(orch)
    session.commit()
    return orch


def _autopilot(session: Session, world: World) -> OrchestrationRun | None:
    ticket, plan, orch = world
    _dispatched_by_autopilot(session, ticket, plan)
    return orch


DISPATCHES = [
    Dispatch("a stage run outside any drive", _standalone, GateSignerKind.GATE_POLICY),
    Dispatch("builtin drive", _builtin, GateSignerKind.GATE_POLICY),
    Dispatch(
        "builtin drive with auto_approve", _builtin_auto_approve, GateSignerKind.AUTO_APPROVE_RUN
    ),
    Dispatch("initiative autopilot", _autopilot, GateSignerKind.AUTOPILOT),
]


def _decided_in_a_persons_place(session: Session, ticket: Ticket) -> None:
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.DEFERRED_UNDECIDED_FINDINGS,
        stage_key=BREAK_TESTS.key,
        reason="Two review findings deferred without a decision.",
        evidence={},
    )


@dataclass(frozen=True)
class Risk:
    """What the gate asks and what the ticket carries; the only inputs that decide."""

    name: str
    stage: WorkflowStageDef
    arrange: Callable[[Session, Ticket], None]
    needs_a_person: bool


def _nothing(_session: Session, _ticket: Ticket) -> None:
    return None


RISKS = [
    Risk("an agent stage's 'may it proceed'", BREAK_TESTS, _nothing, needs_a_person=False),
    Risk("an authored question", RELEASE_CALL, _nothing, needs_a_person=True),
    Risk(
        "'may it proceed' after a decision made in a person's place",
        BREAK_TESTS,
        _decided_in_a_persons_place,
        needs_a_person=True,
    ),
]


def _gate(session: Session, ticket: Ticket, stage: WorkflowStageDef) -> Approval:
    return create_workflow_gate_approval(session, ticket, stage.key, stage.name, stage_def=stage)


@pytest.mark.parametrize("risk", RISKS, ids=lambda r: r.name)
@pytest.mark.parametrize("dispatch", DISPATCHES, ids=lambda d: d.name)
def test_the_same_ticket_gets_the_same_answer_however_it_was_dispatched(
    db_session: Session, world: World, risk: Risk, dispatch: Dispatch
):
    ticket = world[0]
    orch_run = dispatch.arrange(db_session, world)
    risk.arrange(db_session, ticket)

    signer = signer_for_gate(db_session, ticket, orch_run, _gate(db_session, ticket, risk.stage))

    if risk.needs_a_person:
        assert signer is None
    else:
        assert signer is not None
        assert signer.kind is dispatch.records_as, "the run mode names the recorder, nothing more"


@pytest.mark.parametrize("risk", RISKS, ids=lambda r: r.name)
def test_the_autopilots_sweep_of_parked_gates_answers_by_the_same_rule(
    db_session: Session, world: World, risk: Risk
):
    """`_sign_off_parked_gates` signs a gate raised while it was off; it must hold
    the same gates a run holds, not only the authored ones."""
    ticket, plan, _ = world
    _dispatched_by_autopilot(db_session, ticket, plan)
    risk.arrange(db_session, ticket)

    driver = autopilot_may_sign_off(db_session, ticket, _gate(db_session, ticket, risk.stage))

    assert (driver is None) is risk.needs_a_person
