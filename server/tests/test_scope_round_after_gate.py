"""A ticket whose gate passed has settled its scope: findings filed after it are their own tickets.

On lg-carry-product-896 the gate passed and was signed. The gatekeeper filed one
finding it called non-blocking, and the scope round before `done` then reopened
spec. Spec amended the finding in as criterion 13, and every stage from
test-design to the gate went back to pending. CLAUDE.md, *Knowing when a ticket
is done*: "A real defect no criterion covers is a new ticket: file it and pass."

`test_scope_round.py` covers the seeded workflow, which has no gate-type stage.
These tests use one that has a gate, as the live loregarden workflow does.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    OrchestrationRunStatus,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
)
from loregarden.models.domain.stage_types import StageType
from loregarden.services.acceptance_criteria import load_criteria, serialize_criteria
from loregarden.services.auto_decisions import auto_decisions_under
from loregarden.services.criteria_sign_off import decided_in_a_persons_place
from loregarden.services.criterion_gate import before_next_stage
from loregarden.services.discovered_work import undecided
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestrator_decisions import decisions_of
from loregarden.services.scope_round import open_round_if_due, round_due
from loregarden.services.seed import seed_database
from loregarden.services.workflow_service import workflow_instance_for
from loregarden.services.workflow_state import (
    next_executable_stage,
    parse_stage_map,
    set_stage_status,
)
from sqlmodel import Session
from tests.factories import make_workspace_ticket
from tests.test_scope_round import _decide, _file, _stages

STAGES = [
    WorkflowStageDef(key="spec", name="Spec", order=1, agent_id="spec"),
    WorkflowStageDef(key="implement", name="Implement", order=2, agent_id="backend_implementer"),
    WorkflowStageDef(
        key="gate", name="Gate", order=3, agent_id="gatekeeper", stage_type=StageType.GATE.value
    ),
    WorkflowStageDef(key="done", name="Done", order=4, terminal=True),
]
MILESTONE_CRITERION = "The milestone's code map is built for every workspace"


def _run(session: Session, ticket: Ticket, agent_id: str, code: str) -> AgentRun:
    run = AgentRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key="spec" if agent_id == "spec" else "gate",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _gate(stages):
    return next(s for s in stages if s.stage_type == StageType.GATE)


def _orch_run(session: Session, ticket: Ticket) -> OrchestrationRun:
    orch = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        driver="builtin_autopilot",
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch)
    session.commit()
    return orch


def _mark(session: Session, ticket: Ticket, *keys: str) -> None:
    instance, stages = _stages(session, ticket)
    for key in keys:
        set_stage_status(ticket, instance, stages, key, StageStatus.DONE)
    session.add_all([ticket, instance])
    session.commit()


@pytest.fixture(name="source")
def source_fixture(db_session: Session) -> Ticket:
    """A feature on a workflow with a gate, every stage before the gate done."""
    seed_database(db_session)
    milestone = make_workspace_ticket(db_session, "sg-milestone")
    milestone.work_item_type = WorkItemType.MILESTONE
    milestone.acceptance_criteria_json = serialize_criteria([MILESTONE_CRITERION])
    source = make_workspace_ticket(db_session, "sg-source")
    source.work_item_type = WorkItemType.FEATURE
    source.parent_ticket_id = milestone.id
    source.acceptance_criteria_json = serialize_criteria(["It works"])
    template = WorkflowTemplate(
        slug=f"sg-tpl-{uuid4()}",
        name="With a gate",
        stages_json=json.dumps([s.model_dump(mode="json") for s in STAGES]),
        transitions_json="[]",
    )
    db_session.add_all([milestone, source, template])
    db_session.commit()
    OrchestrationService(db_session).ensure_workflow_instance(source, commit=True)
    instance = workflow_instance_for(db_session, source.id)
    instance.template_id = template.id
    instance.stages_json = "[]"
    db_session.add(instance)
    db_session.commit()
    _mark(db_session, source, "spec", "implement")
    assert [s.key for s in _stages(db_session, source)[1]] == [s.key for s in STAGES]
    return source


@pytest.fixture(name="signed")
def signed_fixture(db_session: Session, source: Ticket) -> Ticket:
    """The same feature with its gate passed too: only the terminal stage is left."""
    _mark(db_session, source, "gate")
    return source


def test_a_signed_ticket_defers_its_findings_and_finishes_without_reopening_spec(
    db_session, signed
):
    """lg-carry-product-896: the gatekeeper's own non-blocking finding reopened spec."""
    finding = _file(db_session, _run(db_session, signed, "gatekeeper", "g1"), "F", parent=signed)
    instance, stages = _stages(db_session, signed)
    before = parse_stage_map(instance, stages)
    assert not round_due(db_session, signed, stages, stages[-1])

    assert open_round_if_due(db_session, _orch_run(db_session, signed), signed) is False

    db_session.expire_all()
    instance, stages = _stages(db_session, signed)
    assert parse_stage_map(instance, stages) == before, "no stage reopened"
    assert next_executable_stage(stages, parse_stage_map(instance, stages)) == stages[-1].key
    discovery = db_session.get(Ticket, finding.id)
    assert discovery.state is not TicketState.WONT_DO, "it stays filed as its own ticket"
    assert undecided(db_session, finding.id) is None
    deferred = [
        payload
        for _, payload in decisions_of(db_session, [signed.id])
        if payload.get("decision") == OrchestratorDecision.DEFERRED_AFTER_GATE.value
    ]
    assert len(deferred) == 1 and deferred[0]["findings"] == [finding.external_id]
    assert "gate passed" in deferred[0]["reason"]


def test_a_deferral_after_the_gate_is_reviewable_but_holds_no_gate(db_session, signed):
    _file(db_session, _run(db_session, signed, "gatekeeper", "g1"), "F", parent=signed)
    open_round_if_due(db_session, _orch_run(db_session, signed), signed)

    kinds = [view.decision for view in auto_decisions_under(db_session, signed)]
    assert OrchestratorDecision.DEFERRED_AFTER_GATE in kinds
    parent = db_session.get(Ticket, signed.parent_ticket_id)
    assert decided_in_a_persons_place(db_session, parent) == []


def test_a_spec_run_may_not_amend_a_signed_ticket(db_session, signed):
    finding = _file(db_session, _run(db_session, signed, "gatekeeper", "g1"), "F", parent=signed)
    criteria_before = signed.acceptance_criteria_json

    with pytest.raises(ValueError, match="gate has passed"):
        _decide(db_session, _run(db_session, signed, "spec", "s1"), finding, "amend", criterion="c")

    db_session.refresh(signed)
    assert signed.acceptance_criteria_json == criteria_before
    assert undecided(db_session, finding.id) is not None
    assert (
        _decide(db_session, _run(db_session, signed, "spec", "s2"), finding, "defer")["decision"]
        == "defer"
    )


def test_an_operator_may_still_amend_a_signed_ticket_and_it_reruns_after_spec(db_session, signed):
    finding = _file(db_session, _run(db_session, signed, "gatekeeper", "g1"), "F", parent=signed)

    _decide(db_session, None, finding, "amend", criterion="An operator widened it")

    db_session.refresh(signed)
    assert load_criteria(signed.acceptance_criteria_json)[-1] == "An operator widened it"
    instance, stages = _stages(db_session, signed)
    assert parse_stage_map(instance, stages)[_gate(stages).key] is StageStatus.PENDING


def test_a_round_before_the_gate_still_lets_spec_amend(db_session, source):
    """The gate has not passed, so the round before it is the spec's, as before."""
    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )
    assert open_round_if_due(db_session, _orch_run(db_session, source), source) is False
    instance, stages = _stages(db_session, source)
    assert next_executable_stage(stages, parse_stage_map(instance, stages)) == "spec"

    _decide(
        db_session,
        _run(db_session, source, "spec", "s1"),
        finding,
        "amend",
        criterion="c",
        breaks="regression",
    )
    db_session.refresh(source)
    assert load_criteria(source.acceptance_criteria_json)[-1] == "c"


def test_both_drivers_step_defers_after_the_gate_and_does_not_block(db_session, signed):
    """`before_next_stage` is what the builtin loop and the external harness both call."""
    finding = _file(db_session, _run(db_session, signed, "gatekeeper", "g1"), "F", parent=signed)

    blocked = before_next_stage(db_session, _orch_run(db_session, signed), signed)

    assert blocked is False
    assert undecided(db_session, finding.id) is None
    instance, stages = _stages(db_session, signed)
    assert next_executable_stage(stages, parse_stage_map(instance, stages)) == "done"


def test_a_signed_ticket_with_nothing_filed_records_no_deferral(db_session, signed):
    open_round_if_due(db_session, _orch_run(db_session, signed), signed)
    assert not [
        p
        for _, p in decisions_of(db_session, [signed.id])
        if p.get("decision") == OrchestratorDecision.DEFERRED_AFTER_GATE.value
    ]
