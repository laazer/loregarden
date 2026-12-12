"""static_qa and the gatekeeper stop re-running the stage-boundary checks once migrated."""

from __future__ import annotations

import hashlib
from unittest import mock

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import type_checks_at_the_boundary
from loregarden.db.versions.type_checks_at_the_boundary import (
    MARKER,
    ROLES,
    m_type_checks_at_the_boundary,
)
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


#: What each role told an agent to run by hand, and must no longer say.
REMOVED = {
    "static_qa": ("**Linting & Formatting:**", "**Type Safety:**"),
    "gatekeeper": ("## Verifying the work", "Run the project's own checks"),
}


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_the_seed_carries_the_marker_and_drops_the_hand_run_checks(slug: str) -> None:
    role_file = ROLES[slug].role_file
    assert AGENTS[slug]["role_file"] == role_file
    body = seed_body(role_file)
    assert MARKER in body
    for phrase in REMOVED[slug]:
        assert phrase not in body, phrase


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_an_unedited_role_is_refreshed_once(isolated_db, slug: str) -> None:
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, MARKER)
    with isolated_db.begin() as conn:
        m_type_checks_at_the_boundary(conn)
        m_type_checks_at_the_boundary(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert MARKER in agent.role_body
        assert agent.version == before + 1


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_a_hand_edited_role_is_left_alone(isolated_db, slug: str) -> None:
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, MARKER, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_type_checks_at_the_boundary(conn)
    with Session(isolated_db) as session:
        assert MARKER not in _agent(session, slug).role_body


@pytest.mark.parametrize("slug", sorted(ROLES))
def test_a_hand_edited_body_named_as_superseded_is_refreshed(isolated_db, slug: str) -> None:
    """The live bodies carry Studio edits; the ones compared by hand are named by hash."""
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, MARKER, edited_by="jacob")
        body = _agent(session, slug).role_body
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    with mock.patch.dict(
        type_checks_at_the_boundary.ROLES,
        {slug: ROLES[slug]._replace(superseded_bodies=frozenset({digest}))},
    ):
        with isolated_db.begin() as conn:
            m_type_checks_at_the_boundary(conn)
    with Session(isolated_db) as session:
        assert MARKER in _agent(session, slug).role_body
