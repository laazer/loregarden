"""The full-stack workflow is v3 with one implementer, and v3's open tickets get its new route."""

from __future__ import annotations

import json

import pytest
from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.db.versions.fullstack_implementer_route import TEMPLATE as SOURCE
from loregarden.db.versions.fullstack_workflow import TEMPLATE, m_fullstack_workflow
from loregarden.models.domain import (
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkflowTemplateVersion,
)
from loregarden.services.studio_routing import resolve_classify_route
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket

STAGES = [
    {"key": "spec", "name": "Spec", "order": 1, "agent_id": "spec", "stage_brief": "kept"},
    {
        "key": "implement",
        "name": "Implement",
        "order": 2,
        "stage_type": "classify",
        "agent_id": "backend_implementer",
        "timeout_seconds": 2400,
        "required_evidence": ["real_surface"],
        "classify_routes": [
            {"specialties": ["frontend"], "agent_id": "frontend_implementer"},
            {"specialties": ["backend"], "agent_id": "backend_implementer", "default": True},
        ],
    },
]
PROGRESS = json.dumps(
    [{"key": "spec", "status": "done"}, {"key": "implement", "status": "blocked"}]
)


@pytest.fixture(name="source")
def source_fixture(db_session: Session) -> WorkflowTemplate:
    row = WorkflowTemplate(
        slug=SOURCE,
        name="V3",
        version=23,
        stages_json=json.dumps(STAGES),
        transitions_json='[{"from": "spec", "to": "implement"}]',
        gate_commands_json='["true"]',
    )
    db_session.add(row)
    db_session.commit()
    return row


def _pinned(
    session: Session, row: WorkflowTemplate, name: str, version: int, state: TicketState
) -> WorkflowInstance:
    ticket = make_workspace_ticket(session, name)
    ticket.state = state
    for old in session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).all():
        session.delete(old)
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=row.id,
        template_version=version,
        current_stage_key="implement",
        stages_json=PROGRESS,
    )
    session.add_all([ticket, instance])
    session.commit()
    return instance


def _migrate(session: Session) -> WorkflowTemplate | None:
    m_fullstack_workflow(session.connection())
    session.commit()
    session.expire_all()
    return session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == TEMPLATE)).first()


def test_only_the_implement_agent_differs_from_v3(db_session, source):
    new = _migrate(db_session)

    stages = json.loads(new.stages_json)
    assert stages[0] == STAGES[0]
    changed = {k for k in stages[1] if stages[1][k] != STAGES[1].get(k)}
    assert changed == {"agent_id", "classify_routes"}
    assert new.transitions_json == source.transitions_json
    assert new.gate_commands_json == '["true"]'


@pytest.mark.parametrize(
    ("title", "skill"),
    [
        ("Add an endpoint for the run list", ""),
        ("Polish the settings page layout", ""),
        ("Refactor the retry loop", "refactor"),
    ],
)
def test_every_ticket_gets_the_fullstack_implementer(db_session, source, title, skill):
    stage = WorkflowStageDef(**json.loads(_migrate(db_session).stages_json)[1])
    ticket = Ticket(title=title, description="", external_id="", acceptance_criteria_json="[]")
    assert resolve_classify_route(ticket, stage) == (FULLSTACK_AGENT_ID, skill)


def test_a_second_run_publishes_nothing_more(db_session, source):
    first = _migrate(db_session)
    again = _migrate(db_session)
    assert (again.id, again.version) == (first.id, 1)
    snapshots = db_session.exec(
        select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == first.id)
    ).all()
    assert [s.version for s in snapshots] == [1]


@pytest.mark.parametrize(
    ("version", "state", "lands_on"),
    [
        (21, TicketState.BACKLOG, 23),
        (22, TicketState.BLOCKED, 23),
        (19, TicketState.BACKLOG, 19),  # other stages: its statuses would not fit
        (22, TicketState.DONE, 22),
        (21, TicketState.WONT_DO, 21),
    ],
)
def test_open_tickets_on_a_same_shaped_version_move_with_their_progress(
    db_session, source, version, state, lands_on
):
    instance = _pinned(db_session, source, "fsw-ticket", version, state)
    before = (instance.current_stage_key, instance.stages_json)
    _migrate(db_session)
    db_session.refresh(instance)
    assert instance.template_version == lands_on
    assert (instance.current_stage_key, instance.stages_json) == before


def test_without_v3_nothing_is_published(db_session):
    assert _migrate(db_session) is None
