"""Visual QA is told to hand the human gate its screenshots and pages, once migrated."""

from __future__ import annotations

from loregarden.agents.registry import AGENTS
from loregarden.db.versions import visual_qa_review_kit as module
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


def _agent(session: Session) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == module.SLUG)).one()


def test_the_seed_carries_the_marker():
    assert AGENTS[module.SLUG]["role_file"] == module.ROLE_FILE
    seed = seed_body(module.ROLE_FILE)
    assert module.MARKER in seed


def test_an_unedited_role_is_refreshed_once(isolated_db):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, module.SLUG, module.MARKER)
    with isolated_db.begin() as conn:
        module.m_visual_qa_review_kit(conn)
        module.m_visual_qa_review_kit(conn)
    with Session(isolated_db) as session:
        agent = _agent(session)
        assert module.MARKER in agent.role_body
        assert agent.version == before + 1


def test_a_hand_edited_role_is_left_alone(isolated_db):
    with Session(isolated_db) as session:
        strip_role_marker(session, module.SLUG, module.MARKER, edited_by="jacob")
    with isolated_db.begin() as conn:
        module.m_visual_qa_review_kit(conn)
    with Session(isolated_db) as session:
        assert module.MARKER not in _agent(session).role_body
