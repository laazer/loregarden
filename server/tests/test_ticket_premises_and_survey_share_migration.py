"""`planner` and `reference_surveyor` are refreshed from seeds that carry the new rules."""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import ticket_premises_and_survey_share
from loregarden.db.versions.ticket_premises_and_survey_share import (
    m_ticket_premises_and_survey_share,
)
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

ROLES = ticket_premises_and_survey_share.ROLES


def _seed(role_file: str) -> str:
    """Named `_seed` for the behavioural map in `tests/test_migration_seed_dir.py`."""
    return seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_each_seed_carries_its_marker_and_is_the_registered_role(slug):
    assert AGENTS[slug]["role_file"] == ROLES[slug].role_file
    assert ROLES[slug].marker in _seed(ROLES[slug].role_file)


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_an_unedited_role_is_refreshed_once(isolated_db, slug):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, ROLES[slug].marker)
    with isolated_db.begin() as conn:
        m_ticket_premises_and_survey_share(conn)
        m_ticket_premises_and_survey_share(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert agent.role_body == _seed(ROLES[slug].role_file)
        assert agent.version == before + 1


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_a_role_a_person_edited_is_left_alone(isolated_db, slug):
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, ROLES[slug].marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_ticket_premises_and_survey_share(conn)
    with Session(isolated_db) as session:
        assert ROLES[slug].marker not in _agent(session, slug).role_body
