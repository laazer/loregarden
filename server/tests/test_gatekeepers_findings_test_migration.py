"""The gatekeepers' role bodies gain the findings-test exception, live as well as seeded."""

from __future__ import annotations

import hashlib
import inspect

from loregarden.db.versions import REGISTRY
from loregarden.db.versions import gatekeeper_findings_test_rule as roles_migration
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

MIGRATION_ID = "20261209_gatekeepers_may_write_a_findings_test"

#: `(slug, role_file, marker)` per row, read off the table every
#: `refresh_role_from_seed` caller exports.
ROLE_ROWS = [(slug, row.role_file, row.marker) for slug, row in roles_migration.ROLES.items()]


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


def test_the_id_is_a_literal_twice_and_registered():
    registered = {item.id: item for item in REGISTRY.registered()}

    assert MIGRATION_ID in registered
    assert inspect.getsource(roles_migration).count(f'"{MIGRATION_ID}"') >= 2


def test_each_seed_carries_the_marker_and_the_old_ban_is_gone():
    for _slug, role_file, marker in ROLE_ROWS:
        body = _seed(role_file)
        assert marker in body, role_file
        assert "never modify code or tests" not in body, role_file
        assert "Do not modify implementation or tests" not in body, role_file


def test_both_unedited_roles_are_refreshed_once(isolated_db):
    with Session(isolated_db) as session:
        before = {slug: strip_role_marker(session, slug, marker) for slug, _, marker in ROLE_ROWS}

    with isolated_db.begin() as conn:
        roles_migration.m_gatekeepers_may_write_a_findings_test(conn)
        roles_migration.m_gatekeepers_may_write_a_findings_test(conn)

    with Session(isolated_db) as session:
        for slug, _role_file, marker in ROLE_ROWS:
            agent = _agent(session, slug)
            assert marker in agent.role_body, slug
            assert agent.version == before[slug] + 1, slug


def test_a_hand_edit_the_seed_already_carries_is_refreshed(isolated_db):
    """The live `gatekeeper` row's case: edited in Studio, with a body whose
    sha256 the migration lists as already carried by the seed."""
    slug, _role_file, marker = ROLE_ROWS[0]
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")
        body = _agent(session, slug).role_body
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()

    with isolated_db.begin() as conn:
        roles_migration.refresh_role_from_seed(
            conn,
            migration_id=MIGRATION_ID,
            slug=slug,
            role_file=_role_file,
            marker=marker,
            superseded_bodies=frozenset({digest}),
        )

    with Session(isolated_db) as session:
        assert marker in _agent(session, slug).role_body


def test_any_other_hand_edit_is_left_alone(isolated_db, caplog):
    slug, _role_file, marker = ROLE_ROWS[1]
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")

    with caplog.at_level("WARNING"), isolated_db.begin() as conn:
        roles_migration.m_gatekeepers_may_write_a_findings_test(conn)

    with Session(isolated_db) as session:
        assert marker not in _agent(session, slug).role_body
    assert slug in caplog.text
