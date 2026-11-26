"""The file edits reach the rows an agent actually reads (AC1).

`seed_builtin_skills` skips an existing slug (`services/skill_service.py:236`),
so editing a `SKILL.md` reaches no database that already has that skill. The
same is true of role bodies. Without the migration every agent would keep
reading the old number while the file beside it carries a placeholder — which
is this ticket's own defect, committed by the fix for it.

Two guards, as `plan_skills_name_their_files` and `0137` both had: a row an
operator owns is left alone and counted, and a second run changes nothing.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.db.versions.thresholds_in_skill_bodies import (
    ROLE_BODY_EDITS,
    SKILL_BODY_EDITS,
    m_thresholds_in_skill_bodies,
)
from loregarden.models.domain import Skill, StudioAgent
from loregarden.services.skill_service import seed_builtin_skills
from loregarden.services.studio_service import seed_builtin_agents
from loregarden.services.thresholds.interpolate import PLACEHOLDER_PREFIX
from sqlalchemy import text
from sqlmodel import Session, select
from tests.repo_paths import REPO_ROOT

REPO = Path(REPO_ROOT)
ALL_EDITS = (*SKILL_BODY_EDITS, *ROLE_BODY_EDITS)


@pytest.fixture
def seeded(isolated_db):
    with Session(isolated_db) as session:
        seed_builtin_skills(session)
        seed_builtin_agents(session)
        session.commit()
    return isolated_db


def _skill(session: Session, slug: str) -> Skill:
    return session.exec(select(Skill).where(Skill.slug == slug)).one()


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


def _apply(engine) -> None:
    with engine.begin() as conn:
        m_thresholds_in_skill_bodies(conn)


# --------------------------------------------------------------------------
# AC1 — the migration and the files agree
# --------------------------------------------------------------------------


def test_the_migration_declares_at_least_one_edit():
    """A zero may be the detector: an empty edit list makes every assertion
    below vacuously true and the migration a no-op nobody notices."""
    assert SKILL_BODY_EDITS, "no skill body carries a placeholder"
    assert ROLE_BODY_EDITS, "no role body carries a placeholder"


def test_migration_text_matches_the_skill_files():
    """The `plan_skills_name_their_files` test is the model: the substituted
    text and the authoring files are held together, so a later edit to one
    without the other fails here rather than in a live prompt."""
    for edit in ALL_EDITS:
        source = REPO / edit.source_path
        assert source.exists(), edit.source_path
        body = source.read_text(encoding="utf-8")
        assert edit.after in body, (edit.source_path, edit.after)
        assert edit.before not in body, (edit.source_path, edit.before)


def test_every_substitution_installs_a_placeholder():
    for edit in ALL_EDITS:
        assert PLACEHOLDER_PREFIX in edit.after, edit.source_path
        assert PLACEHOLDER_PREFIX not in edit.before, edit.source_path


def test_a_built_in_row_is_rewritten_and_versioned(seeded):
    with Session(seeded) as session:
        edit = SKILL_BODY_EDITS[0]
        row = _skill(session, edit.slug)
        row.body = row.body.replace(edit.after, edit.before)
        before_version = row.version
        session.add(row)
        session.commit()

    _apply(seeded)

    with Session(seeded) as session:
        row = _skill(session, SKILL_BODY_EDITS[0].slug)
        assert SKILL_BODY_EDITS[0].after in row.body
        assert SKILL_BODY_EDITS[0].before not in row.body
        assert row.version == before_version + 1


def test_a_role_body_is_carried_too(seeded):
    """AC1 names both `skills.body` and `studio_agents.role_body`. Weakness:
    migrating only the skills leaves every role file's number stale, and the
    role body is the longer-lived of the two."""
    with Session(seeded) as session:
        edit = ROLE_BODY_EDITS[0]
        row = _agent(session, edit.slug)
        row.role_body = row.role_body.replace(edit.after, edit.before)
        session.add(row)
        session.commit()

    _apply(seeded)

    with Session(seeded) as session:
        row = _agent(session, ROLE_BODY_EDITS[0].slug)
        assert ROLE_BODY_EDITS[0].after in row.role_body


def test_every_declared_edit_lands_on_its_row(seeded):
    """Weakness: a migration that rewrites the first slug and returns passes
    `test_a_built_in_row_is_rewritten_and_versioned`."""
    with Session(seeded) as session:
        for edit in SKILL_BODY_EDITS:
            row = _skill(session, edit.slug)
            row.body = row.body.replace(edit.after, edit.before)
            session.add(row)
        for edit in ROLE_BODY_EDITS:
            agent = _agent(session, edit.slug)
            agent.role_body = agent.role_body.replace(edit.after, edit.before)
            session.add(agent)
        session.commit()

    _apply(seeded)

    with Session(seeded) as session:
        stale = [e.slug for e in SKILL_BODY_EDITS if e.after not in _skill(session, e.slug).body]
        stale += [
            e.slug for e in ROLE_BODY_EDITS if e.after not in _agent(session, e.slug).role_body
        ]
        assert stale == [], stale


def test_operator_owned_row_is_left_alone(seeded):
    """AC1: a row an operator owns is left alone and counted, never overwritten.
    Nothing in this ticket rewrites an author's text."""
    edit = SKILL_BODY_EDITS[0]
    with Session(seeded) as session:
        row = _skill(session, edit.slug)
        row.body = f"{row.body.replace(edit.after, edit.before)}\n\nMy own note.\n"
        row.built_in = False
        owned_body = row.body
        owned_version = row.version
        session.add(row)
        session.commit()

    _apply(seeded)

    with Session(seeded) as session:
        row = _skill(session, edit.slug)
        assert row.body == owned_body
        assert row.version == owned_version


def test_a_row_an_operator_edited_through_the_ui_is_left_alone(seeded):
    """The `0137` lesson: a person-authored version row marks a body as theirs
    even while `built_in` stays 1. Counting the reconciler as an editor skipped
    25 of 27 bodies on the first live run of that migration, so the inverse
    mistake — ignoring the version history — overwrites a person's text."""
    edit = SKILL_BODY_EDITS[0]
    with Session(seeded) as session:
        row = _skill(session, edit.slug)
        row.body = row.body.replace(edit.after, edit.before)
        session.add(row)
        session.commit()
        session.execute(
            text(
                "INSERT INTO skill_versions (id, skill_id, version, snapshot_json, "
                "created_by, change_note, created_at) VALUES (:id, :s, 99, '{}', "
                "'operator', 'hand edit', '2026-01-01')"
            ),
            {"id": str(uuid4()), "s": row.id},
        )
        session.commit()
        kept = row.body

    _apply(seeded)

    with Session(seeded) as session:
        assert _skill(session, edit.slug).body == kept


def test_the_migration_is_idempotent(seeded):
    """Weakness: a substitution that appends rather than replaces doubles the
    sentence on the second run, and migrations are expected to be re-runnable
    (`DoctorCheck.MIGRATION_LEDGER` exists because nothing enforced that)."""
    _apply(seeded)
    with Session(seeded) as session:
        first = {e.slug: _skill(session, e.slug).body for e in SKILL_BODY_EDITS}
        versions = {e.slug: _skill(session, e.slug).version for e in SKILL_BODY_EDITS}

    _apply(seeded)

    with Session(seeded) as session:
        for edit in SKILL_BODY_EDITS:
            row = _skill(session, edit.slug)
            assert row.body == first[edit.slug], edit.slug
            assert row.version == versions[edit.slug], edit.slug


def test_a_missing_skills_table_is_logged_not_raised(isolated_db, caplog):
    """The house pattern: a migration that runs before its tables exist warns
    and returns. Weakness: raising here breaks every fresh install."""
    with isolated_db.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS skill_versions"))
        conn.execute(text("DROP TABLE IF EXISTS skills"))
    with isolated_db.begin() as conn:
        m_thresholds_in_skill_bodies(conn)
    assert any(record.levelname == "WARNING" for record in caplog.records)


def test_an_operator_owned_row_is_counted_as_not_evaluated_by_the_audit(seeded):
    """AC1/AC5: the row is left alone AND COUNTED — 'nothing checked this' is a
    published number, not a silence. ui-design measured zero operator-owned rows
    today, so this fixture is what proves the detector exists rather than the
    zero proving the absence."""
    from loregarden.services.thresholds.audit import audit_finding, run_audit
    from loregarden.services.thresholds.documents import db_bodies
    from loregarden.services.thresholds.registry import THRESHOLDS

    edit = SKILL_BODY_EDITS[0]
    with Session(seeded) as session:
        row = _skill(session, edit.slug)
        row.body = row.body.replace(edit.after, edit.before)
        row.built_in = False
        session.add(row)
        session.commit()
        bodies = db_bodies(session)

    audit = run_audit(REPO, docs=(), thresholds=THRESHOLDS, db_bodies=bodies)
    named = [name for name in audit.not_evaluated_documents if edit.slug in name]
    assert named, audit.not_evaluated_documents
    assert named[0] in audit_finding(audit).finding
