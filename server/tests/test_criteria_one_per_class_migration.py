"""Spec and ui-design say one criterion per class and per design, once migrated."""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import criteria_one_per_class
from loregarden.db.versions.criteria_one_per_class import m_criteria_one_per_class
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

ROWS = list(criteria_one_per_class.ROLES.items())


def _seed(role_file: str) -> str:
    """Kept as `_seed`: `tests/test_migration_seed_dir.py` calls `module._seed`."""
    return seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize(("slug", "row"), ROWS)
def test_the_seed_file_carries_the_marker_and_is_the_registered_role(slug, row):
    assert AGENTS[slug]["role_file"] == row.role_file
    assert row.marker in seed_body(row.role_file)


def test_the_old_per_place_and_per_decision_rules_are_gone():
    assert "write a criterion per\n  place" not in seed_body("agents/2_spec/spec_v1.md")
    assert "go on the ticket as acceptance criteria" not in seed_body(
        "agents/misc_agents/ui_design_decision_v1.md"
    )


@pytest.mark.parametrize(("slug", "row"), ROWS)
def test_an_unedited_role_is_refreshed_once(isolated_db, slug, row):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, row.marker)
    with isolated_db.begin() as conn:
        m_criteria_one_per_class(conn)
        m_criteria_one_per_class(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert row.marker in agent.role_body
        assert agent.version == before + 1


@pytest.mark.parametrize(("slug", "row"), ROWS)
def test_a_hand_edited_role_is_left_alone(isolated_db, slug, row):
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, row.marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_criteria_one_per_class(conn)
    with Session(isolated_db) as session:
        assert row.marker not in _agent(session, slug).role_body
