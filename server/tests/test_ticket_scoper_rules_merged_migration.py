"""`ticket_scoper` is refreshed from its seed, which merges its July edit's intent in."""

from __future__ import annotations

from loregarden.agents.registry import AGENTS
from loregarden.db.versions import ticket_scoper_rules_merged
from loregarden.db.versions.ticket_scoper_rules_merged import m_ticket_scoper_rules_merged
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

SLUG = "ticket_scoper"
ROW = ticket_scoper_rules_merged.ROLES[SLUG]


def _seed(role_file: str) -> str:
    """Named `_seed` for the behavioural map in `tests/test_migration_seed_dir.py`."""
    return seed_body(role_file)


def _agent(session: Session) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == SLUG)).one()


def test_the_seed_carries_the_marker_and_is_the_registered_role():
    assert AGENTS[SLUG]["role_file"] == ROW.role_file
    assert ROW.marker in _seed(ROW.role_file)


def test_the_seed_asks_without_a_round_cap_only_what_the_operator_alone_decides():
    """Both intents, and neither of the lines that contradicted the other."""
    seed = _seed(ROW.role_file)
    assert "## Grill the operator until the scope is complete" in seed
    assert "## Where the work lands" in seed
    assert "state it as an assumption in your reply" in seed
    assert "Implementation detail a downstream stage can decide is not a question." in seed
    assert "at most one round" not in seed
    assert "suggested_agent" not in seed


def test_an_unedited_role_is_refreshed_once(isolated_db):
    with Session(isolated_db) as session:
        before = strip_role_marker(session, SLUG, ROW.marker)
    with isolated_db.begin() as conn:
        m_ticket_scoper_rules_merged(conn)
        m_ticket_scoper_rules_merged(conn)
    with Session(isolated_db) as session:
        agent = _agent(session)
        assert agent.role_body == _seed(ROW.role_file)
        assert agent.version == before + 1


def test_a_hand_edited_role_it_was_not_checked_against_is_left_alone(isolated_db):
    with Session(isolated_db) as session:
        strip_role_marker(session, SLUG, ROW.marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_ticket_scoper_rules_merged(conn)
    with Session(isolated_db) as session:
        assert ROW.marker not in _agent(session).role_body
