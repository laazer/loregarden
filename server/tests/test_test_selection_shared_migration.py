"""Every role that runs tests points at the shared test-selection rule once migrated."""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import test_selection_shared
from loregarden.db.versions.test_selection_shared import MARKER, m_test_selection_shared
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, seed_path, strip_role_marker

#: `(slug, role_file, marker)` per row, read off the table every
#: `refresh_role_from_seed` caller exports.
ROLE_ROWS = [(slug, row.role_file, row.marker) for slug, row in test_selection_shared.ROLES.items()]


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


def test_the_rule_the_roles_point_at_exists():
    assert (seed_path("agents") / MARKER).is_file()


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROLE_ROWS)
def test_each_seed_file_carries_its_marker_and_is_the_registered_role(slug, role_file, marker):
    assert AGENTS[slug]["role_file"] == role_file
    assert marker in seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize(("slug", "_file", "marker"), ROLE_ROWS)
def test_an_unedited_role_is_refreshed_once(isolated_db, slug, _file, marker):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, marker)
    with isolated_db.begin() as conn:
        m_test_selection_shared(conn)
        m_test_selection_shared(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert marker in agent.role_body
        assert agent.version == before + 1


def test_a_hand_edited_role_is_left_alone(isolated_db):
    slug, _file, marker = ROLE_ROWS[0]
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_test_selection_shared(conn)
    with Session(isolated_db) as session:
        assert marker not in _agent(session, slug).role_body
