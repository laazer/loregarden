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
from loregarden.db.migrations_block_kind_prompts import AUTOMATED_EDITORS
from loregarden.db.versions import thresholds_in_skill_bodies as migration_module
from loregarden.db.versions.thresholds_in_skill_bodies import (
    ROLE_BODY_ALL_EDITS,
    ROLE_BODY_EDITS,
    SKILL_BODY_EDITS,
    BodyEdit,
    m_thresholds_in_skill_bodies,
)
from loregarden.models.domain import Skill, StudioAgent
from loregarden.services.skill_service import seed_builtin_skills
from loregarden.services.studio_service import seed_builtin_agents
from loregarden.services.thresholds.documents import MACHINE_AUTHORS
from loregarden.services.thresholds.interpolate import PLACEHOLDER_PREFIX
from sqlalchemy import text
from sqlmodel import Session, select
from tests.repo_paths import REPO_ROOT

REPO = Path(REPO_ROOT)
#: Every edit the migration applies, in the same enumeration the migration
#: itself uses. Reading two of the four role-body lists here is what made
#: `test_the_migration_carries_every_file_edit_into_the_row` red: it
#: reconstructed a body the migration never produces.
ALL_EDITS = (*SKILL_BODY_EDITS, *ROLE_BODY_ALL_EDITS)
#: The subset that installs a `{{lg:threshold:KEY}}` placeholder. A prose
#: correction and a routing instruction legitimately install none.
SUBSTITUTION_EDITS = (*SKILL_BODY_EDITS, *ROLE_BODY_EDITS)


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
        if edit.before not in edit.after:
            # A routing edit APPENDS a read instruction after the line it keeps,
            # so its `before` is a prefix of its `after` and is still in the
            # file. The invariant that matters for every edit is the one above:
            # the file holds the post-edit text.
            assert edit.before not in body, (edit.source_path, edit.before)


def test_every_substitution_installs_a_placeholder():
    """Only of the substitution lists: a prose correction that dates a
    measurement, and a read instruction that routes a document, carry no
    placeholder and are still edits the migration must apply."""
    for edit in SUBSTITUTION_EDITS:
        assert PLACEHOLDER_PREFIX in edit.after, edit.source_path
        assert PLACEHOLDER_PREFIX not in edit.before, edit.source_path


def test_no_role_body_edit_escapes_the_applied_list():
    """The migration applies `ROLE_BODY_ALL_EDITS` and nothing else.

    The set used to be enumerated three times, and one enumeration held two of
    the four lists — which is how a declared prose correction could sit in the
    module and never reach the row. A fifth list added next month lands in this
    assertion rather than in a `threshold_audit` FAIL nobody can clear.
    """
    declared = [
        (name, value)
        for name, value in vars(migration_module).items()
        if name.endswith("_EDITS") and all(type(item) is BodyEdit for item in value)
    ]
    assert len(declared) >= 4, sorted(name for name, _ in declared)
    applied = {id(edit) for edit in ALL_EDITS}
    unapplied = sorted(
        name for name, value in declared if any(id(edit) not in applied for edit in value)
    )
    assert unapplied == [], f"declared but never applied: {unapplied}"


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


def test_a_role_body_an_operator_edited_is_left_alone(seeded):
    """AC1: 'a row an operator owns is left alone and counted' is stated for
    both `skills.body` and `studio_agents.role_body`, and 'Overwriting an
    operator-edited skill or role body' is out of scope.

    Weakness this covers: `_edit_skill` reads ownership two ways (`built_in`
    and a person's row in `skill_versions`), but `_edit_role` reads only
    `built_in`, so a built-in role body a person edited in Studio is rewritten.
    Every other role-body migration in this tree goes through
    `migrations_role_refresh.refresh_role_from_seed`, which person-gates on
    `studio_agent_versions.created_by` and snapshots what it writes.

    The assertion is over EVERY role-body edit list, so a fix cannot land on
    one slug and leave the rest.
    """
    role_edits = ROLE_BODY_ALL_EDITS
    slugs = sorted({edit.slug for edit in role_edits})
    with Session(seeded) as session:
        kept: dict[str, str] = {}
        for slug in slugs:
            row = _agent(session, slug)
            for edit in role_edits:
                if edit.slug == slug:
                    row.role_body = row.role_body.replace(edit.after, edit.before)
            row.role_body = f"{row.role_body}\n\nMy own note, written in Studio.\n"
            session.add(row)
            session.flush()
            session.execute(
                text(
                    "INSERT INTO studio_agent_versions (id, agent_id, version, "
                    "snapshot_json, created_by, change_note, created_at) VALUES "
                    "(:id, :a, 99, '{}', 'operator', 'hand edit', '2026-01-01')"
                ),
                {"id": str(uuid4()), "a": row.id},
            )
            kept[slug] = row.role_body
        session.commit()

    _apply(seeded)

    with Session(seeded) as session:
        overwritten = [slug for slug in slugs if _agent(session, slug).role_body != kept[slug]]
    assert overwritten == [], f"operator-edited role bodies were rewritten: {overwritten}"


def test_the_machine_authors_are_the_ones_this_tree_writes():
    """A version writer this control plane uses must not read as a person.

    `0137` counted the studio-agent reconciler as an editor and refreshed 2 of
    27 role bodies; `migrations_block_kind_prompts.AUTOMATED_EDITORS` is where
    that lesson is recorded. `MACHINE_AUTHORS` is spelt out separately (that
    module imports `agents.registry`, and the generator imports `documents`),
    so nothing but this test keeps the two in step — and the gap is not
    cosmetic: measured on the live database 2026-11-26, `reconcile` wrote 642
    of 765 `studio_agent_versions` rows, so a list missing it leaves the
    migration writing no role body at all.
    """
    assert AUTOMATED_EDITORS <= set(MACHINE_AUTHORS), sorted(
        AUTOMATED_EDITORS - set(MACHINE_AUTHORS)
    )


# --------------------------------------------------------------------------
# AC1 — the migration carries EVERY file edit into the row, not only the
# placeholder substitutions
# --------------------------------------------------------------------------


def _pre_migration_ref(run_git) -> str:
    """What a row that predates this migration was seeded from, as a git revision.

    `origin/main` until the commit adding the migration lands there; after that,
    that commit's parent, the last `main` a database could have seeded from
    before the migration existed.
    """
    path = Path(migration_module.__file__).resolve().relative_to(REPO.resolve())
    added = run_git(
        ["log", "origin/main", "--diff-filter=A", "--format=%H", "-1", "--", str(path)],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return f"{added}^" if added else "origin/main"


def test_the_migration_carries_every_file_edit_into_the_row():
    """AC1: "the file edits are carried into the rows an agent actually reads".

    A row in a database that predates this change holds the source file as it
    stands on `main`. `seed_builtin_skills` skips an existing slug, so the
    migration is the only thing that moves a file edit into that row — and it
    moves exactly the substitutions it declares. A prose correction made to the
    file and not declared as an edit therefore never reaches the row an agent
    reads, and the `threshold_audit` finding FAILs on it forever.

    So: reconstruct each row as it stands today (the file on `main`), apply the
    migration, and require the result to carry no Tier-1 failure. This covers
    every row the migration rewrites, so dating one sentence and missing another
    still fails here.

    `origin/main` is a moving ref ON PURPOSE (CI checks out full history but
    makes no local `main`), and this test failing after someone else
    lands on it is a deliberate failure rather than a flake: an edit made to one
    of these files without a matching `BodyEdit` is exactly the defect, and the
    already-seeded row is what `main` holds. Declare the edit; do not pin the
    ref.

    Once this migration has landed, `main` holds the files *after* its edits,
    which no pre-migration row ever held; the row is then the file as it stood
    just before the commit that added the migration (`_pre_migration_ref`).
    """
    from loregarden.models.domain.threshold_enums import ResolutionOutcome
    from loregarden.services.git.git_subprocess import run_git
    from loregarden.services.thresholds.documents import SOURCE_DOCS
    from loregarden.services.thresholds.registry import THRESHOLDS
    from loregarden.services.thresholds.scan import QuoteTier, scan_corpus

    base = _pre_migration_ref(run_git)
    tables = {id(edit): "skills.body" for edit in SKILL_BODY_EDITS}
    bodies: dict[str, str] = {}
    for edit in ALL_EDITS:
        table = tables.get(id(edit), "studio_agents.role_body")
        key = f"{table}:{edit.slug}"
        if key not in bodies:
            shown = run_git(
                ["show", f"{base}:{edit.source_path}"],
                cwd=REPO,
                check=True,
                capture_output=True,
                text=True,
            )
            bodies[key] = shown.stdout
        assert edit.before in bodies[key], (key, edit.before)
        bodies[key] = bodies[key].replace(edit.before, edit.after)

    result = scan_corpus(REPO, docs=SOURCE_DOCS, thresholds=THRESHOLDS, db_bodies=bodies)
    failures = [
        f"{q.path}:{q.line} {q.numeral} — {q.outcome.value}"
        for q in result.quotes
        if q.tier is QuoteTier.TIER_1
        and q.outcome in {ResolutionOutcome.MISMATCHED, ResolutionOutcome.NO_CONSTANT}
    ]
    assert failures == [], failures
