"""The visual-QA role is refreshed from its trimmed seed.

That the seed fits the cap as rendered is `test_role_body_cap.py`'s job, for
every role.
"""

from __future__ import annotations

from loregarden.agents.registry import AGENTS
from loregarden.db.versions import visual_qa_role_under_cap
from loregarden.db.versions.visual_qa_role_under_cap import m_visual_qa_role_under_cap
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

SLUG = "visual_qa"
ROW = visual_qa_role_under_cap.ROLES[SLUG]


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`."""
    return seed_body(role_file)


def _agent(session: Session) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == SLUG)).one()


def test_the_seed_carries_the_marker_and_is_the_registered_role():
    assert AGENTS[SLUG]["role_file"] == ROW.role_file
    assert ROW.marker in _seed(ROW.role_file)


def test_an_unedited_role_is_refreshed_once_and_fits(isolated_db):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, SLUG, ROW.marker)
    with isolated_db.begin() as conn:
        m_visual_qa_role_under_cap(conn)
        m_visual_qa_role_under_cap(conn)
    with Session(isolated_db) as session:
        agent = _agent(session)
        assert ROW.marker in agent.role_body
        assert agent.version == before + 1
        assert agent.role_body == _seed(ROW.role_file)


def test_a_hand_edited_role_is_left_alone(isolated_db):
    with Session(isolated_db) as session:
        strip_role_marker(session, SLUG, ROW.marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_visual_qa_role_under_cap(conn)
    with Session(isolated_db) as session:
        assert ROW.marker not in _agent(session).role_body
