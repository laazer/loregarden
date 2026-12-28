"""R8 — the directive reaches reviewers through the database, not through a file.

`agents/executors/cli.py:924-935`: "The executor no longer reads role_file from
the workspace filesystem — the DB is authoritative." So every assertion about what
a reviewer is TOLD reads `studio_agents.role_body` out of the database. A test
asserting on `agent_context/*.md` passes while the whole ticket reaches no agent,
which is the 2026-12-07 plan's mistake and the one R8 exists to stop.

`agent_context/*.md` is asserted too — but only as the migration's SOURCE, read
through `role_refresh_helpers.seed_body`, never as the delivery.
"""

from __future__ import annotations

import pytest
from loregarden.agents.prompt_blocks import ROLE_BODY_CAP
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import review_directive_in_roles as mig
from loregarden.models.domain import StudioAgent
from loregarden.services.thresholds.registry import live_value
from sqlmodel import Session, col, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.role_refresh_helpers import seed_body, strip_role_marker

# OWN_CHECKOUT_ROOT, not REPO_ROOT: every repo file read here — the catalog's
# threshold locator, `lefthook.yml`, `.lefthook/scripts/registry-checks.sh`,
# `code_review_rules_v1.md`, `CLAUDE.md` — is one THIS BRANCH adds or edits.
# Through REPO_ROOT a run that inherits `LOREGARDEN_REPO_ROOT` naming the
# primary checkout (the stage gates do, with cwd in the ticket's worktree)
# reads a tree without those edits, and the assertions fail on files that are
# present and correct beside them. See tests/repo_paths.py.

#: The six reviewer slugs R8 names. `python_reviewer` and `gdscript_reviewer` are
#: here because the omit-Low order lives in their bodies too — the plan found it
#: in six places, not four.
SLUGS = (
    "architecture_reviewer",
    "security_reviewer",
    "static_qa",
    "visual_qa",
    "python_reviewer",
    "gdscript_reviewer",
)

#: Every live phrasing of the order R8 replaces, read off the tree 2026-12-24.
#: Parameterised rather than ANDed into one assertion: a test that checks only
#: "omit Low" passes against `python_reviewer`, whose sentence is
#: "Report Critical → High → Medium findings only" and says the same thing.
OMIT_LOW_PHRASINGS = (
    "omit Low",
    "Critical → High → Medium only",
    "Critical → High → Medium findings only",
)

#: static_qa's own contradiction (`static_qa_v1.md:32`), which orders the
#: opposite of both the budget and the table.
INCLUDE_ALL = "do not omit anything"


def _seed(role_file: str) -> str:
    """Kept as `_seed`: `tests/test_migration_seed_dir.py` calls `module._seed`."""
    return seed_body(role_file)


def _role_bodies(session: Session) -> dict[str, str]:
    rows = session.exec(select(StudioAgent).where(col(StudioAgent.slug).in_(SLUGS))).all()
    return {row.slug: row.role_body or "" for row in rows}


@pytest.fixture
def migrated(isolated_db):
    """Seed the built-ins, then run the migration twice: it must be idempotent,
    and a second run must not bump a version again."""
    with Session(isolated_db) as session:
        for slug in SLUGS:
            strip_role_marker(session, slug, mig.ROLES[slug].marker)
    with isolated_db.begin() as conn:
        mig.m_review_directive_in_roles(conn)
        mig.m_review_directive_in_roles(conn)
    with Session(isolated_db) as session:
        yield _role_bodies(session)


# ---------------------------------------------------------------------------
# The pointer, and what it points at.
# ---------------------------------------------------------------------------


def test_the_migration_covers_exactly_the_six_reviewer_slugs():
    """A migration that rewrites four of six leaves two agents ordering the
    opposite of the table, and every other test in this file still passes."""
    assert set(mig.ROLES) == set(SLUGS), set(mig.ROLES) ^ set(SLUGS)


@pytest.mark.parametrize("slug", SLUGS)
def test_each_row_refreshes_the_role_file_the_registry_declares(slug):
    """The seed a migration copies is `settings.seed_context_dir`'s copy of the
    registry's `role_file`. A row naming a different file refreshes a body the
    executor never loads."""
    assert mig.ROLES[slug].role_file == AGENTS[slug]["role_file"]


def test_the_pointer_is_one_sentence_naming_the_declared_table():
    """R8.a. Six different pointers are six chances to drift; the marker is also
    what `refresh_role_from_seed` uses to decide a row is already refreshed, so a
    per-slug marker makes idempotence per-slug and the drift invisible."""
    markers = {mig.ROLES[slug].marker for slug in SLUGS}

    assert len(markers) == 1, markers
    pointer = markers.pop()
    assert "code_review_rules_v1.md" in pointer, pointer
    assert "Order and severity" in pointer, pointer


def test_the_cited_section_exists_and_carries_the_four_row_table():
    """A pointer at a section that does not exist is worse than the sentence it
    replaced. Read from the tree, which is the migration's source."""
    rules = (
        OWN_CHECKOUT_ROOT / "agent_context/agents/common_assets/code_review_rules_v1.md"
    ).read_text(encoding="utf-8")

    assert "## Order and severity" in rules
    section = rules.split("## Order and severity", 1)[1].split("\n## ", 1)[0]
    for tier in ("Critical", "High", "Medium", "Low"):
        assert tier in section, f"{tier} is not in the declared table"
    assert "downgrade" in section.lower(), section


# ---------------------------------------------------------------------------
# R8.a/b — read from the database.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("slug", SLUGS)
def test_the_role_body_in_the_database_carries_the_pointer(migrated, slug):
    """R8.a. The database, not the file: this is the single assertion the whole
    ticket's delivery rests on."""
    assert mig.ROLES[slug].marker in migrated[slug]


@pytest.mark.parametrize("slug", SLUGS)
@pytest.mark.parametrize("phrasing", OMIT_LOW_PHRASINGS)
def test_no_reviewer_role_body_still_orders_the_three_tier_report(migrated, slug, phrasing):
    """R8.b. Each phrasing separately: the sentence lives in six places in three
    wordings, and a migration that greps for one leaves the others standing
    beside a pointer that contradicts them."""
    assert phrasing not in migrated[slug], f"{slug} still orders: {phrasing}"


def test_static_qa_no_longer_orders_the_opposite_of_the_table(migrated):
    """R8.b's second clause. `static_qa_v1.md:32` orders "Include **all issues**,
    do not omit anything" — against both R2's budget and R3's bottom row. Two
    artefacts disagreeing is what the agent resolves at random."""
    assert INCLUDE_ALL not in migrated["static_qa"]


@pytest.mark.parametrize("slug", SLUGS)
def test_the_seed_file_and_the_database_row_say_the_same_thing(migrated, slug):
    """The lockstep the plan promises. A `.md` left behind is what the next
    person reads and edits, and it reaches nobody."""
    assert migrated[slug] == _seed(mig.ROLES[slug].role_file)


@pytest.mark.parametrize("slug", SLUGS)
def test_the_seed_file_itself_no_longer_carries_the_old_order(slug):
    """Catches the migration that rewrites the database from a seed that still
    carries the sentence — which the DB test above cannot see, because it
    compares the row against that same seed."""
    body = _seed(mig.ROLES[slug].role_file)

    for phrasing in OMIT_LOW_PHRASINGS:
        assert phrasing not in body, f"{mig.ROLES[slug].role_file} still says: {phrasing}"


# ---------------------------------------------------------------------------
# R8.c/d — a person's edit, and the two caps.
# ---------------------------------------------------------------------------


#: A sentence no seed carries, appended to the row this test edits.
#:
#: The edit has to be VISIBLE in the body, not just recorded as a version. The
#: body `strip_role_marker` leaves behind is whatever the BOOT SEEDER loaded
#: (`seed_builtin_agents`, so `settings.agent_context_dir`) minus the marker,
#: while the migration compares a sha against `SUPERSEDED_STATIC_QA` — the sha
#: of static_qa's PRE-CHANGE seed. Wherever `LOREGARDEN_REPO_ROOT` redirects
#: the root at a checkout without this branch's edits (the stage gates do), the
#: two coincide exactly and the migration correctly refreshes a body it declares
#: superseded, so the setup asserted the opposite of what it had built. Adding a
#: sentence makes the row what the docstring says it is in either tree: an edit
#: no row declares superseded.
PERSON_EDIT = "\n\nAlso: jacob's own note, which no seed file carries.\n"


@pytest.mark.parametrize("slug", SLUGS)
def test_a_person_edited_role_row_is_left_alone(isolated_db, slug):
    """R8.c. `refresh_role_from_seed` leaves an edited body alone unless its
    sha256 is declared superseded; a migration that writes unconditionally
    destroys an operator's edit and says nothing."""
    with Session(isolated_db) as session:
        strip_role_marker(session, slug, mig.ROLES[slug].marker, edited_by="jacob")
        row = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
        row.role_body = (row.role_body or "") + PERSON_EDIT
        session.add(row)
        session.commit()
    with isolated_db.begin() as conn:
        mig.m_review_directive_in_roles(conn)

    with Session(isolated_db) as session:
        body = _role_bodies(session)[slug]

    assert mig.ROLES[slug].marker not in body
    assert PERSON_EDIT in body, "the person's edit was overwritten"


@pytest.mark.parametrize("slug", SLUGS)
def test_each_refreshed_role_body_fits_the_cap_the_prompt_applies(migrated, slug):
    """R8.d. `titled_block(cap=ROLE_BODY_CAP)` cuts a body over the cap at a
    section boundary — so a role that grew past it loses its ending, which is
    where the stage-report contract and the pointer both sit."""
    assert len(migrated[slug]) <= ROLE_BODY_CAP, f"{slug}: {len(migrated[slug])}"


def test_claude_md_stays_within_its_byte_budget():
    """R8.d's other half. `CLAUDE.md:162` carries the same pointer, and every
    Claude run pays for the file before its task."""
    budget = live_value(OWN_CHECKOUT_ROOT, "CLAUDE_MD_BUDGET_BYTES")
    assert budget is not None and budget.value, "the budget threshold stopped resolving"
    size = (OWN_CHECKOUT_ROOT / "CLAUDE.md").stat().st_size

    assert size <= budget.value, size


def test_claude_md_points_at_the_declared_table_too():
    """The sixth place the plan found the sentence in. Left as it is, the repo's
    own operating manual contradicts the role bodies the migration just fixed."""
    text = (OWN_CHECKOUT_ROOT / "CLAUDE.md").read_text(encoding="utf-8")

    assert "omit Low" not in text
    assert "Order and severity" in text
