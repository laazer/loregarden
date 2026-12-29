"""The learning and debugger rows stop naming a missing file and an old reload once migrated."""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import stale_learning_and_debugger_roles
from loregarden.db.versions.stale_learning_and_debugger_roles import (
    m_stale_learning_and_debugger_roles,
)
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

#: `(slug, role_file, marker)` per row, read off the table every
#: `refresh_role_from_seed` caller exports.
ROLE_ROWS = [
    (slug, row.role_file, row.marker)
    for slug, row in stale_learning_and_debugger_roles.ROLES.items()
]
#: What each live row said before, and must not say after.
STALE = {"learning": "project_board/", "debugger": ".self-improve-restart"}


def _seed(role_file: str) -> str:
    """Kept as `_seed`: the behavioural map in `tests/test_migration_seed_dir.py` calls it."""
    return seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROLE_ROWS)
def test_each_seed_file_is_the_registered_role_without_the_stale_text(slug, role_file, marker):
    assert AGENTS[slug]["role_file"] == role_file
    assert marker in seed_body(role_file)
    assert STALE[slug] not in seed_body(role_file)


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROLE_ROWS)
def test_a_stale_role_is_refreshed_once(isolated_db, slug, role_file, marker):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, marker)
        agent = _agent(session, slug)
        agent.role_body += f"\n- {STALE[slug]}\n"
        session.add(agent)
        session.commit()
    with isolated_db.begin() as conn:
        m_stale_learning_and_debugger_roles(conn)
        m_stale_learning_and_debugger_roles(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert agent.role_body == seed_body(role_file)
        assert agent.version == before + 1


def test_a_hand_edited_role_is_left_alone(isolated_db):
    slug, _file, marker = ROLE_ROWS[0]
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_stale_learning_and_debugger_roles(conn)
    with Session(isolated_db) as session:
        assert marker not in _agent(session, slug).role_body
