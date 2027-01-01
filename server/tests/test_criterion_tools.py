"""`loregarden_settle_criterion`: only the stage that owns a disposition may record it.

An implementer that could mark its own criteria met would be grading its own
work, so met belongs to the verify stage (or, in a workflow with none, the AC
gate that settles criteria, as Blobert TDD's does) and delegated to the spec
stage, each on its own ticket. An operator may record either.
"""

from __future__ import annotations

import json

import pytest
from loregarden.mcp.criterion_tools import CRITERION_TOOL_DEFINITIONS
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    CriterionDisposition,
    RunStatus,
    Ticket,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.acceptance_criteria import load_criteria, serialize_criteria
from loregarden.services.criterion_ledger import settlements_of, unsettled
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket

CRITERION = "Errors name the arm"
TEST_ID = "server/tests/test_arms.py::test_names_the_arm"


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    seed_database(db_session)
    ticket = make_workspace_ticket(db_session, "ct-ticket")
    ticket.acceptance_criteria_json = serialize_criteria([CRITERION])
    db_session.add(ticket)
    db_session.commit()
    # A met settlement must name a test the gate can find in the checkout.
    root = resolve_ticket_root(db_session, ticket, workspace_for_ticket(db_session, ticket))
    test_file = root / TEST_ID.split("::")[0]
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text("def test_names_the_arm():\n    assert True\n", encoding="utf-8")
    return ticket


def _run(session: Session, ticket: Ticket, agent_id: str) -> AgentRun:
    run = AgentRun(
        run_code=f"{agent_id}-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key=agent_id,
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    return run


def _settle(session: Session, run: AgentRun | None, **arguments) -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_settle_criterion",
            normalize_tool_arguments(
                "loregarden_settle_criterion", {"reason": "because", **arguments}
            ),
            orchestrated=run is not None,
            run_id=run.id if run else "",
        )
    )


def test_the_verify_stage_records_a_criterion_met(db_session, ticket):
    result = _settle(
        db_session,
        _run(db_session, ticket, "verifier"),
        ticket_id=ticket.id,
        criterion=CRITERION,
        disposition="met",
        tests=[TEST_ID],
    )
    assert result["disposition"] == "met" and result["settled_by"].startswith("run:")
    assert unsettled(db_session, ticket) == []


@pytest.mark.parametrize(
    ("agent", "disposition"),
    [("backend_implementer", "met"), ("spec", "met"), ("verifier", "delegated")],
)
def test_no_other_stage_may_record_it(db_session, ticket, agent, disposition):
    other = make_workspace_ticket(db_session, "ct-other")
    with pytest.raises(ValueError, match="recorded"):
        _settle(
            db_session,
            _run(db_session, ticket, agent),
            ticket_id=ticket.id,
            criterion=CRITERION,
            disposition=disposition,
            tests=[TEST_ID],
            target_ticket_id=other.id,
        )


def test_a_verifier_on_another_ticket_may_not_record_it(db_session, ticket):
    other = make_workspace_ticket(db_session, "ct-other")
    with pytest.raises(ValueError, match="recorded"):
        _settle(
            db_session,
            _run(db_session, other, "verifier"),
            ticket_id=ticket.id,
            criterion=CRITERION,
            disposition="met",
            tests=[TEST_ID],
        )


def test_the_spec_delegates_and_the_target_is_given_the_exact_text(db_session, ticket):
    # No criteria of its own: this asserts the target's WHOLE list is the
    # delegated text, so the factory's runnable-by-default criterion would
    # make it a two-item list and say nothing about the delegation.
    target = make_workspace_ticket(db_session, "ct-target", acceptance_criteria=[])
    _settle(
        db_session,
        _run(db_session, ticket, "spec"),
        ticket_id=ticket.id,
        criterion=CRITERION,
        disposition="delegated",
        target_ticket_id=target.external_id,
    )
    db_session.refresh(target)
    assert load_criteria(target.acceptance_criteria_json) == [CRITERION]
    row = settlements_of(db_session, ticket)[CRITERION]
    assert (
        row.disposition is CriterionDisposition.DELEGATED
        and row.delegated_to_ticket_id == target.id
    )


def test_an_operator_may_record_either(db_session, ticket):
    assert (
        _settle(
            db_session,
            None,
            ticket_id=ticket.id,
            criterion=CRITERION,
            disposition="met",
            tests=[TEST_ID],
        )["settled_by"]
        == "operator"
    )


@pytest.mark.parametrize("names_a_target", [False, True])
def test_a_criterion_is_not_waived_by_hand(db_session, ticket, names_a_target):
    """It used to be read as delegated: given to a named target, or refused for lacking one."""
    other = make_workspace_ticket(db_session, "ct-other")
    target = {"target_ticket_id": other.id} if names_a_target else {}
    with pytest.raises(ValueError, match="not settled waived by hand"):
        _settle(
            db_session,
            None,
            ticket_id=ticket.id,
            criterion=CRITERION,
            disposition="waived",
            **target,
        )
    db_session.refresh(other)
    assert CRITERION not in load_criteria(other.acceptance_criteria_json)
    assert unsettled(db_session, ticket) == [CRITERION]


def test_the_tool_offers_only_what_a_caller_may_record():
    (tool,) = CRITERION_TOOL_DEFINITIONS
    offered = tool["inputSchema"]["properties"]["disposition"]["enum"]
    assert offered == ["met", "delegated", "person"]


@pytest.fixture(name="blobert_ticket")
def blobert_ticket_fixture(db_session: Session, ticket: Ticket) -> Ticket:
    """The same ticket on a Blobert-shaped workflow: no verify stage, an AC gate."""
    stages = [
        {"key": "implement", "name": "Implement", "agent_id": "core_simulation", "order": 1},
        {"key": "script_review", "name": "Review", "agent_id": "static_qa", "order": 2},
        {
            "key": "ac_gate",
            "name": "AC Gate",
            "agent_id": "ac_gatekeeper",
            "order": 3,
            "stage_type": "gate",
        },
        {"key": "done", "name": "Done", "order": 4, "terminal": True},
    ]
    return _use_workflow(db_session, ticket, "ct-blobert", stages)


def _use_workflow(session: Session, ticket: Ticket, slug: str, stages: list[dict]) -> Ticket:
    template = WorkflowTemplate(slug=slug, name=slug, stages_json=json.dumps(stages))
    session.add(template)
    session.flush()
    workspace = session.exec(select(Workspace).where(Workspace.id == ticket.workspace_id)).one()
    workspace.workflow_template_id = template.id
    session.add(workspace)
    session.commit()
    return ticket


@pytest.fixture(name="verify_ticket")
def verify_ticket_fixture(db_session: Session, ticket: Ticket) -> Ticket:
    """The same ticket on a workflow with a verify stage before the gate."""
    stages = [
        {"key": "implement", "name": "Implement", "agent_id": "backend_implementer", "order": 1},
        {"key": "verify", "name": "Verify", "agent_id": "verifier", "order": 2},
        {"key": "gate", "name": "Gate", "agent_id": "gatekeeper", "order": 3, "stage_type": "gate"},
        {"key": "done", "name": "Done", "order": 4, "terminal": True},
    ]
    return _use_workflow(db_session, ticket, "ct-verify", stages)


def _repair_run(session: Session, ticket: Ticket, stage_key: str) -> AgentRun:
    """The repair turn the orchestrator arms on a blocked stage (`services.block_repair`)."""
    run = _run(session, ticket, "repair")
    run.stage_key = stage_key
    session.add(run)
    session.commit()
    return run


def test_a_repair_turn_on_the_verify_stage_records_a_criterion_met(db_session, verify_ticket):
    result = _settle(
        db_session,
        _repair_run(db_session, verify_ticket, "verify"),
        ticket_id=verify_ticket.id,
        criterion=CRITERION,
        disposition="met",
        tests=[TEST_ID],
    )
    assert result["disposition"] == "met" and result["settled_by"].startswith("run:")
    assert unsettled(db_session, verify_ticket) == []


def test_a_repair_turn_on_another_stage_may_not_record_it(db_session, verify_ticket):
    with pytest.raises(ValueError, match="recorded"):
        _settle(
            db_session,
            _repair_run(db_session, verify_ticket, "implement"),
            ticket_id=verify_ticket.id,
            criterion=CRITERION,
            disposition="met",
            tests=[TEST_ID],
        )


def test_a_verify_repair_turn_on_another_ticket_may_not_record_it(db_session, verify_ticket):
    other = make_workspace_ticket(db_session, "ct-other")
    with pytest.raises(ValueError, match="recorded"):
        _settle(
            db_session,
            _repair_run(db_session, other, "verify"),
            ticket_id=verify_ticket.id,
            criterion=CRITERION,
            disposition="met",
            tests=[TEST_ID],
        )


def test_the_ac_gate_records_a_criterion_met_where_there_is_no_verify_stage(
    db_session, blobert_ticket
):
    result = _settle(
        db_session,
        _run(db_session, blobert_ticket, "ac_gatekeeper"),
        ticket_id=blobert_ticket.id,
        criterion=CRITERION,
        disposition="met",
        tests=[TEST_ID],
    )
    assert result["disposition"] == "met"
    assert unsettled(db_session, blobert_ticket) == []


@pytest.mark.parametrize("agent", ["core_simulation", "static_qa"])
def test_no_other_blobert_stage_may_record_it_met(db_session, blobert_ticket, agent):
    with pytest.raises(ValueError, match="recorded"):
        _settle(
            db_session,
            _run(db_session, blobert_ticket, agent),
            ticket_id=blobert_ticket.id,
            criterion=CRITERION,
            disposition="met",
            tests=[TEST_ID],
        )


def test_an_ac_gatekeeper_may_not_record_it_on_a_workflow_it_does_not_gate(db_session, ticket):
    with pytest.raises(ValueError, match="recorded"):
        _settle(
            db_session,
            _run(db_session, ticket, "ac_gatekeeper"),
            ticket_id=ticket.id,
            criterion=CRITERION,
            disposition="met",
            tests=[TEST_ID],
        )
