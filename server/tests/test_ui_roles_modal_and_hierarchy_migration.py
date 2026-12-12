"""Visual QA and the UI design agent carry the modal rule and the hierarchy
checklist once migrated, and a hand-edited role is left alone."""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import ui_roles_modal_and_hierarchy
from loregarden.db.versions.ui_roles_modal_and_hierarchy import m_ui_roles_modal_and_hierarchy
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

#: `(slug, role_file, marker)` per row, read off the table every
#: `refresh_role_from_seed` caller exports.
ROLE_ROWS = [
    (slug, row.role_file, row.marker) for slug, row in ui_roles_modal_and_hierarchy.ROLES.items()
]


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROLE_ROWS)
def test_each_seed_file_carries_its_marker_and_is_the_registered_role(slug, role_file, marker):
    assert AGENTS[slug]["role_file"] == role_file
    assert marker in seed_body(role_file)


def test_unedited_roles_are_refreshed_once(isolated_db):
    with Session(isolated_db) as session:
        before = {slug: strip_role_marker(session, slug, marker) for slug, _, marker in ROLE_ROWS}
    with isolated_db.begin() as conn:
        m_ui_roles_modal_and_hierarchy(conn)
        m_ui_roles_modal_and_hierarchy(conn)
    with Session(isolated_db) as session:
        for slug, _, marker in ROLE_ROWS:
            agent = _agent(session, slug)
            assert marker in agent.role_body
            assert agent.version == before[slug] + 1


def test_a_hand_edited_role_is_left_alone_and_the_other_still_refreshes(isolated_db):
    (edited, _, edited_marker), (other, _, other_marker) = ROLE_ROWS
    with Session(isolated_db) as session:
        strip_role_marker(session, edited, edited_marker, edited_by="jacob")
        strip_role_marker(session, other, other_marker)
    with isolated_db.begin() as conn:
        m_ui_roles_modal_and_hierarchy(conn)
    with Session(isolated_db) as session:
        assert edited_marker not in _agent(session, edited).role_body
        assert other_marker in _agent(session, other).role_body
