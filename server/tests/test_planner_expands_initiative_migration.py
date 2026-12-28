"""The initiative planner's role carries *How you expand the initiative* once migrated."""

from __future__ import annotations

from loregarden.agents.registry import AGENTS
from loregarden.db.versions import planner_expands_initiative
from loregarden.db.versions.planner_expands_initiative import m_planner_expands_initiative
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

#: The one row the migration refreshes, read off its `ROLES` table rather
#: than its scalars, so this test goes through the shape every caller exports.
SLUG, _ROW = next(iter(planner_expands_initiative.ROLES.items()))
ROLE_FILE, MARKER = _ROW.role_file, _ROW.marker


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


def _agent(session: Session) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == SLUG)).one()


def test_the_seed_file_carries_the_marker_and_is_the_registered_role():
    assert AGENTS[SLUG]["role_file"] == ROLE_FILE
    assert MARKER in seed_body(ROLE_FILE)


def test_an_unedited_role_is_refreshed_once(isolated_db):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, SLUG, MARKER)
    with isolated_db.begin() as conn:
        m_planner_expands_initiative(conn)
        m_planner_expands_initiative(conn)
    with Session(isolated_db) as session:
        agent = _agent(session)
        assert MARKER in agent.role_body
        assert "never create, edit or close tickets" not in agent.role_body
        assert agent.version == before + 1


def test_a_hand_edited_role_is_left_alone(isolated_db):
    with Session(isolated_db) as session:
        strip_role_marker(session, SLUG, MARKER, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_planner_expands_initiative(conn)
    with Session(isolated_db) as session:
        assert MARKER not in _agent(session).role_body
