"""`gatekeeper`, `triage` and `repair` are refreshed from seeds that cover their edits."""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import edited_roles_restored
from loregarden.db.versions.edited_roles_restored import m_edited_roles_restored
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

ROLES = edited_roles_restored.ROLES


def _seed(role_file: str) -> str:
    """Named `_seed` for the behavioural map in `tests/test_migration_seed_dir.py`."""
    return seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_each_seed_carries_its_marker_and_is_the_registered_role(slug):
    assert AGENTS[slug]["role_file"] == ROLES[slug].role_file
    assert ROLES[slug].marker in _seed(ROLES[slug].role_file)


def test_the_triage_seed_names_every_block_kind_the_contract_has():
    section = _seed(ROLES["triage"].role_file).split("## Blocks have a kind", 1)[1]
    for kind in ("harness", "work", "decision", "human_action", "tickets"):
        assert f"`{kind}`" in section


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_an_unedited_role_is_refreshed_once(isolated_db, slug):
    row = ROLES[slug]
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, row.marker)
    with isolated_db.begin() as conn:
        m_edited_roles_restored(conn)
        m_edited_roles_restored(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert agent.role_body == _seed(row.role_file)
        assert agent.version == before + 1


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_a_hand_edited_role_it_was_not_compared_with_is_left_alone(isolated_db, slug):
    row = ROLES[slug]
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, row.marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_edited_roles_restored(conn)
    with Session(isolated_db) as session:
        assert row.marker not in _agent(session, slug).role_body
