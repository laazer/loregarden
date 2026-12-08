"""The three observed-outcome columns arrive by one append-only migration.

lg-verdict-outcome-137, S4. `agent_runs` gains `observed_outcome` (the rung),
`observed_undetermined` (why there is none) and `observed_outcome_at` (when it
was graded) — a disposition split across three nullable columns rather than one,
because "not graded yet" and "graded, and undeterminable" are different facts
and a single nullable rung cannot tell them apart.

**ADD COLUMN only, and no index on any of the three.** `agent_runs` carries
deferred `stdout`/`stderr` inline and is scanned by every reaper: a table
rebuild would copy every overflow page, and a speculative index costs that on
every write for a read nobody has measured yet. The one index that table does
carry (`status`) was added against a measurement — 277MB of I/O per pass at
1,224 rows (0127). Measure first.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.db import versions
from loregarden.db.migration_utils import table_columns
from loregarden.db.versions import REGISTRY, observed_outcome_on_runs
from loregarden.models.domain import AgentRun
from sqlalchemy import text

RUNG_COLUMN = "observed_outcome"
REASON_COLUMN = "observed_undetermined"
STAMP_COLUMN = "observed_outcome_at"
NEW_COLUMNS = {RUNG_COLUMN, REASON_COLUMN, STAMP_COLUMN}

#: The frozen list's tip. The migration's own id must sort above it.
ROOT = "0151_ticket_criteria_checked"


def _legacy_agent_runs_table(conn) -> None:
    """`agent_runs` as it stood before this migration: none of the three columns."""
    conn.execute(text("DROP TABLE IF EXISTS agent_runs"))
    conn.execute(
        text(
            """
            CREATE TABLE agent_runs (
                id VARCHAR PRIMARY KEY,
                run_code VARCHAR NOT NULL,
                ticket_id VARCHAR,
                workspace_id VARCHAR NOT NULL,
                agent_id VARCHAR NOT NULL DEFAULT '',
                stage_key VARCHAR NOT NULL DEFAULT '',
                status VARCHAR NOT NULL DEFAULT 'queued',
                stdout TEXT NOT NULL DEFAULT '',
                stderr TEXT NOT NULL DEFAULT '',
                created_at DATETIME,
                started_at DATETIME,
                finished_at DATETIME
            )
            """
        )
    )


def _apply(conn) -> None:
    observed_outcome_on_runs.m_observed_outcome_on_runs(conn)


def test_the_three_columns_are_added_to_an_old_table(isolated_db):
    with isolated_db.begin() as conn:
        _legacy_agent_runs_table(conn)
        assert not (table_columns(conn, "agent_runs") & NEW_COLUMNS)
        _apply(conn)
        assert NEW_COLUMNS <= table_columns(conn, "agent_runs")


def test_applying_it_twice_is_a_no_op(isolated_db):
    """Append-only and re-runnable: the suite runs every migration twice, and a
    ledger repair replays it."""
    with isolated_db.begin() as conn:
        _legacy_agent_runs_table(conn)
        _apply(conn)
        before = table_columns(conn, "agent_runs")
        _apply(conn)
        assert table_columns(conn, "agent_runs") == before


def test_it_adds_nothing_but_the_three_columns(isolated_db):
    """A fourth column here is a second record of the same fact. The derived
    confidence and its history belong to lg-verdict-outcome-138."""
    with isolated_db.begin() as conn:
        _legacy_agent_runs_table(conn)
        before = table_columns(conn, "agent_runs")
        _apply(conn)
        after = table_columns(conn, "agent_runs")
    assert after - before == NEW_COLUMNS


def test_a_row_written_before_the_migration_reads_back_ungraded(isolated_db):
    """NULL across all three means "nobody has graded this run", which is what
    candidate selection reads. Never a default that looks like a clean pass."""
    with isolated_db.begin() as conn:
        _legacy_agent_runs_table(conn)
        conn.execute(
            text(
                "INSERT INTO agent_runs (id, run_code, workspace_id) VALUES ('r1', 'RUN-1', 'ws1')"
            )
        )
        _apply(conn)
        row = conn.execute(
            text(
                f"SELECT {RUNG_COLUMN}, {REASON_COLUMN}, {STAMP_COLUMN} "  # noqa: S608 - constants
                "FROM agent_runs WHERE id = 'r1'"
            )
        ).one()
    assert list(row) == [None, None, None]


def test_it_rebuilds_no_table():
    """A SQLite rebuild of `agent_runs` copies every deferred stdout page. The
    migration's own source must hold no table creation and no table swap."""
    body = Path(observed_outcome_on_runs.__file__).read_text(encoding="utf-8").upper()

    for forbidden in ("CREATE TABLE", "INSERT INTO AGENT_RUNS", "RENAME TO", "DROP TABLE"):
        assert forbidden not in body, f"{forbidden} rebuilds the table"


def test_it_creates_no_index_on_any_of_the_three(isolated_db):
    """Measure first: every reaper scans this table and each index is paid on
    every write."""
    with isolated_db.begin() as conn:
        _legacy_agent_runs_table(conn)
        _apply(conn)
        indexed = {
            info[2]
            for index in conn.execute(text("PRAGMA index_list(agent_runs)")).all()
            for info in conn.execute(text(f"PRAGMA index_info('{index[1]}')")).all()  # noqa: S608
        }
    assert not (indexed & NEW_COLUMNS)


def test_a_partial_schema_is_left_alone(isolated_db):
    """The migration suite builds partial schemas; a migration that assumes its
    table exists fails those builds."""
    with isolated_db.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS agent_runs"))
        _apply(conn)


def test_the_model_mirrors_every_column_the_migration_adds():
    """A migration whose model does not match is a column nothing reads."""
    fields = set(AgentRun.model_fields)

    assert NEW_COLUMNS <= fields
    for name in sorted(NEW_COLUMNS):
        assert AgentRun.model_fields[name].default is None, (
            f"{name} defaults to NULL so an ungraded run is 'nobody graded it', not a value"
        )


def test_the_migration_id_is_registered_once_and_sorts_above_the_frozen_tip():
    entries = REGISTRY.registered()
    ids = [entry.id for entry in entries]

    assert ids.count(observed_outcome_on_runs.MIGRATION_ID) == 1
    mine = next(e for e in entries if e.id == observed_outcome_on_runs.MIGRATION_ID)
    assert mine.after in [*ids, ROOT], (
        f"after={mine.after!r} names no registered migration — re-read the newest id "
        "on origin/main at implement time"
    )
    assert observed_outcome_on_runs.MIGRATION_ID > ROOT


def test_exactly_one_migration_adds_these_columns():
    """Two migrations adding the same column is how a replay double-applies."""
    package = Path(versions.__file__).parent
    adders = sorted(
        path.stem
        for path in package.glob("*.py")
        if RUNG_COLUMN in path.read_text(encoding="utf-8")
    )

    assert adders == [Path(observed_outcome_on_runs.__file__).stem]


@pytest.mark.parametrize(
    ("column", "sqlite_type"),
    [(RUNG_COLUMN, "VARCHAR"), (REASON_COLUMN, "VARCHAR"), (STAMP_COLUMN, "DATETIME")],
)
def test_each_column_has_the_type_its_value_is_stored_as(isolated_db, column, sqlite_type):
    """The two enums are stored as their string values, as
    `learning_applications.outcome` already is."""
    with isolated_db.begin() as conn:
        _legacy_agent_runs_table(conn)
        _apply(conn)
        info = {row[1]: row[2] for row in conn.execute(text("PRAGMA table_info(agent_runs)")).all()}

    assert info[column].upper().startswith(sqlite_type)
