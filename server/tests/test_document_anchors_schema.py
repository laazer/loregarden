"""R5 and R0: the database refuses the lie, and the vocabulary that spells it.

Specification artifacts 3/8 and 6/8 (lg-code-knowledge-1189).

`document_anchorings` carries one row per anchored artifact VERSION;
`document_anchors` one row per anchored source file. The CHECK that matters is
on the first of them — `NOT (state = 'fresh' AND anchor_count = 0)` — and it
must be created WITH the table, because SQLite does not enforce a CHECK added
to an existing table without a rebuild.

AC5 says the INSERT is refused by the DATABASE, not by the service: the tests
below issue raw SQL and bypass the service entirely. A test that went through
the service would prove the service.

SQLite's CHECK cannot reference another table, so `anchor_count` is a column on
the same row. That denormalisation is why the registered invariant
ANCHOR_COUNTS_MATCH_THEIR_ANCHOR_ROWS exists, and why the CHECK alone is not
the whole fix.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from loregarden.models.domain import document_anchor_tables  # noqa: F401 - registers the tables
from loregarden.models.domain.document_anchor_enums import (
    AnchorDrift,
    CitationResolution,
    DocumentFreshness,
)
from loregarden.services import document_anchors
from loregarden.services.invariant_registry import INVARIANTS
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel

ANCHORING_TABLE = "document_anchorings"
ANCHOR_TABLE = "document_anchors"

#: One anchoring row, with every column the spec names, as raw SQL. The state
#: and the count are the two values under test, so they are parameters.
INSERT_ANCHORING = text(
    f"INSERT INTO {ANCHORING_TABLE} "
    "(id, artifact_id, anchored_at, anchored_by, body_hash, anchor_count, state, "
    " foreign_citation_count) "
    "VALUES (:id, :artifact, '2026-12-01T00:00:00', 'operator', 'beef', :count, :state, 0)"
)


def _without_foreign_keys(engine):
    """Keep SQLite's foreign keys off for every connection of *engine*.

    `db.session` registers `PRAGMA foreign_keys=ON` on the `Engine` class, so
    every connection in the process enforces them — and these tests INSERT an
    `artifact_id` naming no artifact ON PURPOSE: the subject is the CHECK, and
    building a whole document to reach a raw INSERT would put the service back
    inside a test that exists to bypass it. A one-shot PRAGMA holds only while
    the pool hands back that same connection, which is a coincidence rather
    than a fixture, so it is registered per connect instead.
    """

    @event.listens_for(engine, "connect")
    def _off(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.close()

    return engine


@pytest.fixture(name="bare_engine")
def bare_engine_fixture(tmp_path: Path):
    """A database built from the models' own metadata — `__table_args__` as declared."""
    engine = _without_foreign_keys(create_engine(f"sqlite:///{tmp_path / 'declared.db'}"))
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture(name="migrated_engine")
def migrated_engine_fixture(tmp_path: Path):
    """A database that reached this schema the way a live one does: the tables
    absent, then the migration applied.

    Not `metadata.create_all` — that builds the table from `__table_args__` and
    would prove nothing about the migration. SQLite does not enforce a CHECK
    bolted on with ALTER TABLE, so a migration that creates the table without the
    constraint, or adds it afterwards, ships the constraint disabled while
    `test_insert_fresh_with_zero_anchors_is_refused_by_the_database` still passes.
    """
    from loregarden.db.migrations import apply_migrations

    engine = _without_foreign_keys(create_engine(f"sqlite:///{tmp_path / 'migrated.db'}"))
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {ANCHOR_TABLE}"))
        conn.execute(text(f"DROP TABLE IF EXISTS {ANCHORING_TABLE}"))
    apply_migrations(engine)
    # `apply_migrations` turns foreign keys OFF for the run and back ON at the
    # end, on its own connection, which then returns to the pool carrying ON —
    # so the connect listener above, which fires only on a physical connect,
    # never sees it again. Disposing the pool forces the next connection to be
    # a new one.
    engine.dispose()
    with engine.connect() as conn:
        built = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table' AND name = :name"),
            {"name": ANCHORING_TABLE},
        ).first()
    assert built is not None, f"no registered migration creates {ANCHORING_TABLE}"
    return engine


def _insert(engine, *, state: str, count: int, row_id: str = "row-1") -> None:
    with engine.begin() as conn:
        conn.execute(
            INSERT_ANCHORING,
            {"id": row_id, "artifact": "artifact-1", "count": count, "state": state},
        )


# ==========================================================================
# AC5 — the database refuses it
# ==========================================================================


def test_insert_fresh_with_zero_anchors_is_refused_by_the_database(bare_engine):
    """AC5, the named test. Raw SQL, no service: the refusal is the database's."""
    with pytest.raises(IntegrityError):
        _insert(bare_engine, state=DocumentFreshness.FRESH.value, count=0)


def test_the_check_survives_the_migration(migrated_engine):
    """AC5, the named test. The same refusal on a database built the way a live
    one is, not only under `metadata.create_all`. SQLite does not enforce a
    CHECK bolted on with ALTER TABLE, so these two can disagree."""
    with pytest.raises(IntegrityError):
        _insert(migrated_engine, state=DocumentFreshness.FRESH.value, count=0)


def test_an_unanchored_row_with_zero_anchors_is_allowed(bare_engine, migrated_engine):
    """BREAK: the over-refusing mutant. `CHECK (anchor_count > 0)` passes both
    tests above and refuses the day-one state of all 1,930 documents, every one
    of which holds zero anchors and state `unanchored`. The constraint forbids
    one combination, not a count."""
    _insert(bare_engine, state=DocumentFreshness.UNANCHORED.value, count=0)
    _insert(migrated_engine, state=DocumentFreshness.UNANCHORED.value, count=0, row_id="row-2")


def test_a_fresh_row_with_anchors_is_allowed(bare_engine):
    """BREAK: the inverted mutant. `CHECK (NOT (state = 'fresh' AND anchor_count > 0))`
    also refuses the named INSERT above, and refuses every honest row."""
    _insert(bare_engine, state=DocumentFreshness.FRESH.value, count=3, row_id="row-3")


def test_the_check_is_declared_on_the_table_rather_than_added_to_it(bare_engine):
    """AC5 constraint. The table must be CREATEd with the constraint. Read it out
    of SQLite's own stored DDL, which is where an ALTER-added CHECK is absent."""
    with bare_engine.connect() as conn:
        ddl = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"),
            {"name": ANCHORING_TABLE},
        ).scalar_one()

    assert "CHECK" in ddl.upper(), ddl
    assert "anchor_count" in ddl


def test_anchor_count_lives_on_the_anchoring_row_because_sqlite_cannot_look_elsewhere(bare_engine):
    """AC5. The denormalisation the invariant exists for, asserted as schema so
    a later tidy-up that "normalises" it away fails here rather than in prod."""
    columns = {column.name for column in SQLModel.metadata.tables[ANCHORING_TABLE].columns}

    assert {"artifact_id", "anchored_at", "anchored_by", "body_hash", "anchor_count", "state"} <= (
        columns
    )
    assert {"foreign_citation_count", "reanchor_reason"} <= columns
    anchor_columns = {column.name for column in SQLModel.metadata.tables[ANCHOR_TABLE].columns}
    assert {"anchoring_id", "path", "blob_hash", "resolution"} <= anchor_columns


def test_one_artifact_version_holds_at_most_one_anchoring(bare_engine):
    """BREAK: without the UNIQUE on `artifact_id` a second anchoring row is a
    second answer for one document, and whichever the reader happens to pick is
    the state — a non-deterministic verdict with no error anywhere."""
    _insert(bare_engine, state=DocumentFreshness.UNANCHORED.value, count=0, row_id="first")

    with pytest.raises(IntegrityError):
        _insert(bare_engine, state=DocumentFreshness.UNANCHORED.value, count=0, row_id="second")


# ==========================================================================
# AC5 — the invariant behind the denormalisation
# ==========================================================================

INVARIANT_NAME = "anchor_counts_match_their_anchor_rows"


def test_the_anchor_count_invariant_is_registered():
    """AC5. A CHECK over a column nothing reconciles is a number that drifts."""
    names = {invariant.name for invariant in INVARIANTS}

    assert INVARIANT_NAME in names, sorted(names)
    invariant = next(i for i in INVARIANTS if i.name == INVARIANT_NAME)
    assert invariant.repair is not None, "a skewed count is repairable from the rows themselves"
    assert invariant.prevented_by, "a DEFECT invariant names the test proving its guard"
    assert "document_anchors_schema" in invariant.prevented_by or "anchor" in (
        invariant.prevented_by
    )


# ==========================================================================
# R0 — the vocabulary, and the split that keeps the predicate importable
# ==========================================================================


def test_the_five_freshness_members_and_their_wire_values():
    """R0. Each VALUE is read by the client and over MCP, so it is a wire format
    and not an implementation detail. FIVE members, never a boolean (AC3)."""
    assert {member.name: member.value for member in DocumentFreshness} == {
        "FRESH": "fresh",
        "DRIFTED": "drifted",
        "UNANCHORED": "unanchored",
        "SOURCE_GONE": "source_gone",
        "DETECTOR_UNAVAILABLE": "detector_unavailable",
    }


def test_the_citation_and_drift_vocabularies():
    assert {member.name: member.value for member in CitationResolution} == {
        "EXACT": "exact",
        "SUFFIX_UNIQUE": "suffix_unique",
        "AMBIGUOUS": "ambiguous",
        "FOREIGN": "foreign",
    }
    # Two members, not three. `UNCHANGED` was declared and emitted nowhere:
    # `freshness._compare` lists only what MOVED, which
    # `test_the_drift_list_names_only_what_actually_moved` holds it to, and a
    # wire member no producer can emit is a branch every reader must write and
    # no test can reach. How many anchors were READ is `anchor_count`.
    assert {member.name: member.value for member in AnchorDrift} == {
        "CHANGED": "changed",
        "MISSING": "missing",
    }


def test_each_enum_is_a_str_enum_so_its_value_travels_as_itself():
    """R0. A plain Enum serialises as `DocumentFreshness.FRESH` over MCP."""
    for enum in (DocumentFreshness, CitationResolution, AnchorDrift):
        assert issubclass(enum, str), enum


def test_no_grounding_verdict_member_is_reused():
    """R0 constraint. `GroundingVerdict.MOVED` has no referent for a file-content
    hash, and its UNVERIFIABLE conflates "no index" with "detector down", which
    AC10 separates into SOURCE_GONE and DETECTOR_UNAVAILABLE."""
    from loregarden.models.domain.symbol_map_enums import GroundingVerdict

    assert not ({m.value for m in DocumentFreshness} & {m.value for m in GroundingVerdict})


def _module_path(module) -> Path:
    return Path(module.__file__).resolve()


def test_freshness_does_not_import_the_writer():
    """R0, the named assertion. The gate, the four read paths, the MCP tools and
    the API import the predicate; none of them may be made to pull in the writer,
    exactly as `symbol_map/freshness.py` is split from `store.py`."""
    package = _module_path(document_anchors).parent
    tree = ast.parse((package / "freshness.py").read_text(encoding="utf-8"))
    imported = {
        name
        for node in ast.walk(tree)
        for name in (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else ([node.module or ""] + [alias.name for alias in node.names])
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }

    assert not any("reanchor" in name for name in imported), sorted(imported)


def test_the_package_docstring_says_how_it_differs_from_grounding():
    """R0 constraint, and its stated mitigation: a second module named
    `freshness.py` invites a reader to assume the symbol map's. The docstring is
    required, not optional."""
    docstring = document_anchors.__doc__ or ""

    assert "grounding" in docstring.lower()
    assert "symbol" in docstring.lower()
