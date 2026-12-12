"""0147: the design and visual-QA roles ask what a surface is for, not only its shape."""

from __future__ import annotations

import json

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db import migrations_ux_purpose
from loregarden.db.migrations_ux_purpose import m_ux_purpose_in_design_lanes
from loregarden.models.domain import StudioAgent, WorkflowTemplate
from sqlalchemy import text
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

#: `(slug, role_file, marker)` per row, read off the table every
#: `refresh_role_from_seed` caller exports.
ROLE_ROWS = [(slug, row.role_file, row.marker) for slug, row in migrations_ux_purpose.ROLES.items()]


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROLE_ROWS)
def test_each_seed_file_carries_its_marker_and_is_the_registered_role(slug, role_file, marker):
    assert AGENTS[slug]["role_file"] == role_file
    assert marker in seed_body(role_file)


def _body(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize(("slug", "_file", "marker"), ROLE_ROWS)
def test_an_unedited_role_is_refreshed_from_its_seed(isolated_db, slug, _file, marker):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, marker)
    with isolated_db.begin() as conn:
        m_ux_purpose_in_design_lanes(conn)
    with Session(isolated_db) as session:
        agent = _body(session, slug)
        assert marker in agent.role_body
        assert agent.version == before + 1


def test_a_hand_edited_role_is_left_alone(isolated_db):
    slug, _file, marker = ROLE_ROWS[1]
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_ux_purpose_in_design_lanes(conn)
    with Session(isolated_db) as session:
        assert marker not in _body(session, slug).role_body


def _design_brief(conn) -> str | None:
    row = conn.execute(
        text("SELECT stages_json FROM workflow_templates WHERE slug='studio-loregarden-tdd-v3'")
    ).fetchone()
    if row is None:
        return None
    stages = json.loads(row[0])
    return next(s.get("stage_brief") or "" for s in stages if s.get("key") == "ui-design")


@pytest.fixture
def v3_template(isolated_db):
    """The v3 template as 0123 left it: a design stage carrying the five-states brief."""
    with Session(isolated_db) as session:
        session.add(
            WorkflowTemplate(
                slug="studio-loregarden-tdd-v3",
                name="v3",
                stages_json=json.dumps(
                    [
                        {
                            "key": "ui-design",
                            "name": "UI design",
                            "order": 1,
                            "stage_brief": "Name the loading, empty and error states.",
                        },
                        {"key": "done", "name": "Done", "order": 2, "terminal": True},
                    ]
                ),
            )
        )
        session.commit()
    return isolated_db


def test_the_design_brief_gains_the_three_questions_once(v3_template):
    with v3_template.begin() as conn:
        m_ux_purpose_in_design_lanes(conn)
        once = _design_brief(conn)
        m_ux_purpose_in_design_lanes(conn)
        twice = _design_brief(conn)

    assert once.startswith("Name the loading, empty and error states.")
    assert "question it answers" in once
    assert "largest realistic volume" in once
    assert twice == once
