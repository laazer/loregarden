"""The static QA lane leaves v3's review stage, and the roles that take its place are refreshed."""

from __future__ import annotations

import json

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import static_qa_into_architecture
from loregarden.db.versions.static_qa_into_architecture import (
    m_static_qa_into_architecture,
)
from loregarden.models.domain import (
    StudioAgent,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
    WorkflowTemplateVersion,
)
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket
from tests.role_refresh_helpers import seed_body, strip_role_marker

ROWS = [
    pytest.param(slug, row.role_file, row.marker, id=slug)
    for slug, row in static_qa_into_architecture.ROLES.items()
]


def _seed(role_file: str) -> str:
    """Named for the behavioural map in `tests/test_migration_seed_dir.py`."""
    return seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROWS)
def test_the_seed_file_carries_the_marker_and_is_the_registered_role(slug, role_file, marker):
    assert AGENTS[slug]["role_file"] == role_file
    assert marker in seed_body(role_file)


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROWS)
def test_an_unedited_role_is_refreshed_once(isolated_db, slug, role_file, marker):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, marker)
    with isolated_db.begin() as conn:
        m_static_qa_into_architecture(conn)
        m_static_qa_into_architecture(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert agent.role_body.strip() == seed_body(role_file).strip()
        assert agent.version == before + 1


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROWS)
def test_a_hand_edited_role_is_left_alone(isolated_db, slug, role_file, marker):
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_static_qa_into_architecture(conn)
    with Session(isolated_db) as session:
        assert marker not in _agent(session, slug).role_body


LANES = ["architecture_reviewer", "static_qa", "security_reviewer", "visual_qa"]


def _template(session: Session, slug: str, lanes: list[str]) -> WorkflowTemplate:
    stages = [
        {"key": "implement", "name": "Implement", "order": 1, "agent_id": "backend_implementer"},
        {
            "key": "review",
            "name": "Review",
            "order": 2,
            "stage_type": "parallel",
            "parallel_agents": [{"agent_id": lane, "dispatch_when_paths": ["x"]} for lane in lanes],
        },
    ]
    row = WorkflowTemplate(slug=slug, name=slug, version=5, stages_json=json.dumps(stages))
    session.add(row)
    session.commit()
    return row


def _migrate(session: Session, row: WorkflowTemplate) -> list[dict]:
    m_static_qa_into_architecture(session.connection())
    session.commit()
    session.refresh(row)
    return json.loads(row.stages_json)


@pytest.mark.parametrize("slug", static_qa_into_architecture.TEMPLATES)
def test_only_the_static_qa_lane_goes_and_only_once(db_session, slug):
    row = _template(db_session, slug, LANES)
    before = json.loads(row.stages_json)

    _migrate(db_session, row)
    after = _migrate(db_session, row)

    before[1]["parallel_agents"].pop(1)
    assert after == before
    assert row.version == 6
    snapshots = db_session.exec(
        select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == row.id)
    ).all()
    assert [s.version for s in snapshots] == [6]


def test_without_an_architecture_lane_static_qa_stays(db_session):
    slug = static_qa_into_architecture.V3
    row = _template(db_session, slug, ["static_qa", "security_reviewer"])
    before = json.loads(row.stages_json)
    assert _migrate(db_session, row) == before
    assert row.version == 5


@pytest.mark.parametrize(
    ("version", "stage", "state", "lands_on"),
    [
        (5, "implement", TicketState.BACKLOG, 6),
        (5, "review", TicketState.IN_PROGRESS, 5),  # its lanes may be running
        (4, "implement", TicketState.BACKLOG, 4),
        (5, "implement", TicketState.DONE, 5),
    ],
)
def test_open_tickets_move_with_their_progress(db_session, version, stage, state, lands_on):
    row = _template(db_session, static_qa_into_architecture.V3, LANES)
    ticket = make_workspace_ticket(db_session, "sqa-ticket")
    ticket.state = state
    for old in db_session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).all():
        db_session.delete(old)
    progress = json.dumps([{"key": "implement", "status": "blocked"}])
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=row.id,
        template_version=version,
        current_stage_key=stage,
        stages_json=progress,
    )
    db_session.add_all([ticket, instance])
    db_session.commit()
    before = instance.stages_json  # closing a ticket rewrites its open statuses

    _migrate(db_session, row)

    db_session.refresh(instance)
    assert (instance.template_version, instance.stages_json) == (lands_on, before)
