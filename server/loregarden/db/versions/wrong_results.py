"""The wrong-result instrument: one row per correctness defect in completed work.

See `models.domain.wrong_result_tables`. The table starts empty.

`ix_wrong_results_result_key` is the point of the migration, not decoration: the
service does insert-or-get on that key and SQLite has one writer, so the unique
index plus insert-or-get is the whole concurrency fix for two runs filing the
same defect at once. A `unique=True` that never reached a migration leaves the
model looking right and two rows in the table.

Each statement guards itself, so the migration is a no-op on a database that
already has the table or any of its indexes, and a partial build is completed
rather than failed.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_INDEXES = {
    "ix_wrong_results_result_key": (
        "CREATE UNIQUE INDEX ix_wrong_results_result_key ON wrong_results (result_key)"
    ),
    "ix_wrong_results_ticket_id": (
        "CREATE INDEX ix_wrong_results_ticket_id ON wrong_results (ticket_id)"
    ),
    "ix_wrong_results_criterion_settlement_id": (
        "CREATE INDEX ix_wrong_results_criterion_settlement_id "
        "ON wrong_results (criterion_settlement_id)"
    ),
    "ix_wrong_results_discovered_by": (
        "CREATE INDEX ix_wrong_results_discovered_by ON wrong_results (discovered_by)"
    ),
    "ix_wrong_results_first_seen_at": (
        "CREATE INDEX ix_wrong_results_first_seen_at ON wrong_results (first_seen_at)"
    ),
}


@migration("20261216_wrong_results", after="20261215_friction_loops_and_evidence")
def m_wrong_results(conn: Connection) -> None:
    if not table_exists(conn, "wrong_results"):
        conn.execute(
            text(
                "CREATE TABLE wrong_results ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "result_key VARCHAR NOT NULL, "
                "ticket_id VARCHAR NOT NULL REFERENCES tickets(id), "
                "what_was_wrong VARCHAR NOT NULL, "
                "completed_by VARCHAR NOT NULL, "
                "criterion VARCHAR NOT NULL DEFAULT '', "
                "criterion_settlement_id VARCHAR REFERENCES criterion_settlements(id), "
                "discovered_by VARCHAR NOT NULL, "
                "how_discovered VARCHAR NOT NULL DEFAULT '', "
                "could_a_check_have_caught_it BOOLEAN NOT NULL DEFAULT 0, "
                "run_id VARCHAR NOT NULL DEFAULT '', "
                "first_seen_at DATETIME NOT NULL, "
                "last_seen_at DATETIME NOT NULL"
                ")"
            )
        )
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
