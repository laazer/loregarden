"""`product-tdd` offers the full-stack implementer, and its open tickets move up to it."""

from __future__ import annotations

import json

import pytest
from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.db.versions.product_fullstack_route import (
    TEMPLATE,
    m_product_fullstack_route,
)
from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
    WorkflowTemplateVersion,
)
from loregarden.services.stages.branch_owner import branch_owner
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket
from tests.test_fullstack_implementer_route_migration import ROUTES


def _at_v22(session: Session) -> WorkflowTemplate:
    """The seeded `product-tdd` row, put back to one implement stage without the route."""
    row = session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == TEMPLATE)).one()
    for snapshot in session.exec(
        select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == row.id)
    ).all():
        session.delete(snapshot)
    stage = {
        "key": "implement",
        "name": "Implement",
        "order": 1,
        "stage_type": "classify",
        "agent_id": "backend_implementer",
        "classify_routes": ROUTES,
    }
    row.stages_json = json.dumps([stage])
    row.version = 22
    session.add(row)
    session.commit()
    return row


def _migrate(session: Session) -> None:
    m_product_fullstack_route(session.connection())
    session.commit()
    session.expire_all()


def _agents(row: WorkflowTemplate) -> list[str]:
    return [route["agent_id"] for route in json.loads(row.stages_json)[0]["classify_routes"]]


def test_the_route_is_added_once_ahead_of_the_default(db_session):
    row = _at_v22(db_session)
    _migrate(db_session)
    _migrate(db_session)

    assert _agents(row) == ["frontend_implementer", FULLSTACK_AGENT_ID, "backend_implementer"]
    assert row.version == 23
    versions = db_session.exec(
        select(WorkflowTemplateVersion.version).where(WorkflowTemplateVersion.template_id == row.id)
    ).all()
    assert versions == [23]


@pytest.mark.parametrize(
    ("state", "pinned", "after"),
    [
        (TicketState.IN_PROGRESS, 22, 23),
        (TicketState.DONE, 22, 22),
        (TicketState.IN_PROGRESS, 21, 21),
    ],
)
def test_only_open_tickets_on_the_version_before_move(db_session, state, pinned, after):
    row = _at_v22(db_session)
    ticket = make_workspace_ticket(db_session, "pinned")
    ticket.state = state
    status = "done" if state is TicketState.DONE else "running"
    statuses = json.dumps([{"key": "implement", "status": status}])
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=row.id,
        template_version=pinned,
        current_stage_key="implement",
        stages_json=statuses,
    )
    db_session.add_all([ticket, instance])
    db_session.commit()

    _migrate(db_session)

    assert instance.template_version == after
    assert instance.stages_json == statuses


def test_a_ticket_with_files_in_both_trees_goes_to_the_full_stack_implementer(db_session):
    row = _at_v22(db_session)
    ticket = make_workspace_ticket(db_session, "both-trees")
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=row.id,
            template_version=22,
            current_stage_key="implement",
            stages_json="[]",
        )
    )
    db_session.add(
        AgentRun(
            run_code="td",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="test_designer",
            stage_key="test-design",
            status=RunStatus.SUCCEEDED,
            changed_paths_json='["server/a/tests/test_a.py", "client/src/a.test.tsx"]',
        )
    )
    db_session.commit()
    _migrate(db_session)
    _, stages = resolve_ticket_stages(db_session, ticket)

    owner = branch_owner(db_session, ticket, stages[0])

    assert owner is not None and owner.agent_id == FULLSTACK_AGENT_ID
