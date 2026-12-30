"""loregarden's implement stage offers the full-stack implementer (lg-adopt-from-3488)."""

from __future__ import annotations

import json

from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.db.versions.fullstack_implementer_route import (
    TEMPLATE,
    m_fullstack_implementer_route,
)
from loregarden.models.domain import WorkflowTemplate, WorkflowTemplateVersion
from sqlmodel import Session, select

ROUTES = [
    {"specialties": ["frontend"], "agent_id": "frontend_implementer"},
    {"specialties": ["backend"], "agent_id": "backend_implementer", "default": True},
]


def _template(session: Session, slug: str, routes: list[dict]) -> WorkflowTemplate:
    for old in session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == slug)).all():
        session.delete(old)
    session.commit()
    row = WorkflowTemplate(
        slug=slug,
        name=slug,
        version=22,
        stages_json=json.dumps(
            [
                {
                    "key": "implement",
                    "name": "Implement",
                    "order": 1,
                    "stage_type": "classify",
                    "agent_id": "backend_implementer",
                    "classify_routes": routes,
                }
            ]
        ),
        transitions_json="[]",
    )
    session.add(row)
    session.commit()
    return row


def _run(session: Session, row: WorkflowTemplate) -> list[dict]:
    m_fullstack_implementer_route(session.connection())
    session.commit()
    session.refresh(row)
    return json.loads(row.stages_json)[0]["classify_routes"]


def test_the_route_is_added_once_and_the_rest_are_unchanged(db_session):
    row = _template(db_session, TEMPLATE, ROUTES)

    once = _run(db_session, row)
    twice = _run(db_session, row)

    assert [r["agent_id"] for r in once] == [
        "frontend_implementer",
        FULLSTACK_AGENT_ID,
        "backend_implementer",  # the default fallback stays last
    ]
    assert [once[0], once[2]] == ROUTES
    assert twice == once
    assert row.version == 23, "the second pass must not publish another version"
    snapshots = db_session.exec(
        select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == row.id)
    ).all()
    assert [s.version for s in snapshots] == [23]


def test_another_template_is_not_changed(db_session):
    _template(db_session, TEMPLATE, ROUTES)
    other = _template(db_session, "other-tdd", ROUTES)
    assert _run(db_session, other) == ROUTES
    assert other.version == 22
