"""Two append-only tables: an initiative's appetite versions, and its baselines.

`lg-cycles-one-2852` AC2. See `models.domain.initiative_tables`.

Additive only: two new tables, no column added to and no row changed on
anything that already exists. There is **no backfill**, deliberately. All seven
live initiatives honestly have no appetite, the Appetite band's empty state
says so in words, and the blueprint cannot be accepted without one — so
inventing a number for them would replace an honest unknown with a fiction, and
it is the one state production actually has.

Neither table carries a mutable current-value column. Current is
``max(version)`` and original is version 1, which is what keeps "the original
appetite stays readable after any rebaseline" an invariant rather than
something a writer has to remember.

Each statement guards itself: both tables and both indexes are created only
when missing, and the suite runs every migration twice.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

#: Spelled out again in the decorator below, deliberately. The shared-database
#: guard reads this package's SOURCE with `ids_declared_in_source` to decide
#: which migrations `origin/main` ships, and it only sees a string literal.
MIGRATION_ID = "20261203_initiative_appetite_and_baseline"

_TABLES = {
    "initiative_appetite_versions": (
        "CREATE TABLE initiative_appetite_versions ("
        "id VARCHAR NOT NULL PRIMARY KEY, "
        "initiative_id VARCHAR NOT NULL REFERENCES tickets(id), "
        "version INTEGER NOT NULL, "
        "appetite_cycles INTEGER NOT NULL, "
        "source VARCHAR NOT NULL, "
        "note VARCHAR NOT NULL DEFAULT '', "
        "created_by VARCHAR NOT NULL DEFAULT '', "
        "created_at DATETIME NOT NULL, "
        "CONSTRAINT uq_initiative_appetite_version UNIQUE (initiative_id, version)"
        ")"
    ),
    "initiative_baselines": (
        "CREATE TABLE initiative_baselines ("
        "id VARCHAR NOT NULL PRIMARY KEY, "
        "initiative_id VARCHAR NOT NULL REFERENCES tickets(id), "
        "version INTEGER NOT NULL, "
        "appetite_version INTEGER NOT NULL, "
        "pieces_json VARCHAR NOT NULL DEFAULT '[]', "
        "created_at DATETIME NOT NULL, "
        "CONSTRAINT uq_initiative_baseline_version UNIQUE (initiative_id, version)"
        ")"
    ),
}

_INDEXES = {
    "ix_initiative_appetite_versions_initiative_id": (
        "CREATE INDEX ix_initiative_appetite_versions_initiative_id "
        "ON initiative_appetite_versions (initiative_id)"
    ),
    "ix_initiative_baselines_initiative_id": (
        "CREATE INDEX ix_initiative_baselines_initiative_id ON initiative_baselines (initiative_id)"
    ),
}


@migration("20261203_initiative_appetite_and_baseline", after="20261202_planner_expands_initiative")
def m_initiative_appetite_and_baseline(conn: Connection) -> None:
    for table, ddl in _TABLES.items():
        if not table_exists(conn, table):
            conn.execute(text(ddl))
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
