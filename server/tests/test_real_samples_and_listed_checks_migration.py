"""The test designer and full-stack roles carry their new sections once migrated."""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import real_samples_and_listed_checks
from loregarden.db.versions.real_samples_and_listed_checks import (
    m_real_samples_and_listed_checks,
)
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

ROWS = [
    pytest.param(slug, row.role_file, row.marker, id=slug)
    for slug, row in real_samples_and_listed_checks.ROLES.items()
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
        m_real_samples_and_listed_checks(conn)
        m_real_samples_and_listed_checks(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert agent.role_body.strip() == seed_body(role_file).strip()
        assert agent.version == before + 1


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROWS)
def test_a_hand_edited_role_is_left_alone(isolated_db, slug, role_file, marker):
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_real_samples_and_listed_checks(conn)
    with Session(isolated_db) as session:
        assert marker not in _agent(session, slug).role_body
