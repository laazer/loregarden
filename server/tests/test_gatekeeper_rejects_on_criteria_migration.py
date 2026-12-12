"""20261108: the gatekeeper's reject rule is copied in from its seed file.

R2. The module this migration had none of: it exports `ROLES`, calls
`refresh_role_from_seed`, and until now was the one `refresh_role_from_seed`
caller the behavioural map in `tests/test_migration_seed_dir.py` could not
reach, because there was no test module to hang `_seed` on.

It carries the two arms all 21 sibling pairs carry — an unedited body is
refreshed from the seed, a body a person edited is left alone — so the map
covers it the way it covers every other caller, rather than by a census mention.
"""

from __future__ import annotations

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import gatekeeper_rejects_on_criteria
from loregarden.db.versions.gatekeeper_rejects_on_criteria import (
    MARKER,
    ROLE_FILE,
    m_gatekeeper_rejects_on_criteria,
)
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

#: `(slug, role_file, marker)` per row, read off the table the migration
#: exports — never a hand-written copy of it, so a row added to `ROLES` is
#: covered by existing.
ROLE_ROWS = [
    (slug, row.role_file, row.marker) for slug, row in gatekeeper_rejects_on_criteria.ROLES.items()
]


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; `seed_body`
    resolves under `settings.seed_context_dir`, the checkout this code ships
    from, which is the setting the migration itself reads."""
    return seed_body(role_file)


def test_the_seed_the_migration_copies_carries_the_marker_it_gates_on():
    """R2. A seed shipping without `MARKER` makes the refresh a permanent no-op.

    `refresh_role_from_seed` returns without writing when `marker not in
    role_body` (`migrations_role_refresh.py:107`), and only logs — so a seed
    edited to drop the sentence leaves every install on the old role with
    nothing failing. This is the assertion that catches it, and it reads the
    file through `_seed`, the same setting the migration reads.
    """
    assert MARKER in _seed(ROLE_FILE)


@pytest.mark.parametrize(("slug", "role_file", "marker"), ROLE_ROWS)
def test_each_row_is_the_registered_role_file_and_carries_its_marker(slug, role_file, marker):
    """R2. The row points at the file the registry gives the slug, not another one."""
    assert AGENTS[slug]["role_file"] == role_file
    assert marker in seed_body(role_file)


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


@pytest.mark.parametrize(("slug", "_file", "marker"), ROLE_ROWS)
def test_an_unedited_role_is_refreshed_once(isolated_db, slug, _file, marker):
    """R2, arm one. Mutant: refresh on every run, bumping the version each time.

    The migration is run TWICE and the version asserted to have moved by exactly
    one, so a refresh that is not marker-gated fails here rather than quietly
    writing a new version on every boot.
    """
    with Session(isolated_db) as session:
        before = strip_role_marker(session, slug, marker)
    with isolated_db.begin() as conn:
        m_gatekeeper_rejects_on_criteria(conn)
        m_gatekeeper_rejects_on_criteria(conn)
    with Session(isolated_db) as session:
        agent = _agent(session, slug)
        assert marker in agent.role_body
        assert agent.version == before + 1


def test_a_hand_edited_role_is_left_alone(isolated_db):
    """R2, arm two. Mutant: drop the person-gate and overwrite an operator's text.

    The body is stripped of the marker AND given a version written by a person,
    which is the only state the guard reads. Its sha256 is not in `SUPERSEDED`
    — `strip_role_marker` produces a body the migration's author never compared
    with the seed — so the refresh must decline.
    """
    slug, _file, marker = ROLE_ROWS[0]
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, marker, edited_by="jacob")
    with isolated_db.begin() as conn:
        m_gatekeeper_rejects_on_criteria(conn)
    with Session(isolated_db) as session:
        assert marker not in _agent(session, slug).role_body


def test_a_database_with_no_agent_rows_is_not_an_error(isolated_db):
    """Edge: a fresh install migrates before any agent is seeded.

    `refresh_role_from_seed` returns `False` on a missing row. Asserted so a
    change that raises there turns a first boot into a failed migration.
    """
    with isolated_db.begin() as conn:
        m_gatekeeper_rejects_on_criteria(conn)
    with Session(isolated_db) as session:
        assert session.exec(select(StudioAgent)).all() == []
