"""What a finding is when it is filed: a repeat of an open ticket, or its source's own work.

See `services.finding_intake`. Adds to `ticket_discoveries` the files a finding
named that its source ticket had changed, and the open tickets its filer said it
differs from, with the reason; and creates `finding_occurrences`, one row per
further sighting of a defect already filed. Nothing is backfilled: the defaults
read as "named no file of its source" and "matched nothing", which is what a
row filed before the check could say. Each statement guards itself.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_INDEXES = {
    "ix_finding_occurrences_ticket_id": (
        "CREATE INDEX ix_finding_occurrences_ticket_id ON finding_occurrences (ticket_id)"
    ),
    "ix_finding_occurrences_agent_run_id": (
        "CREATE INDEX ix_finding_occurrences_agent_run_id ON finding_occurrences (agent_run_id)"
    ),
    "ix_finding_occurrences_source_ticket_id": (
        "CREATE INDEX ix_finding_occurrences_source_ticket_id "
        "ON finding_occurrences (source_ticket_id)"
    ),
}


@migration("20261217_finding_intake", after="20261216_verifier_settles_amended_only")
def m_finding_intake(conn: Connection) -> None:
    if table_exists(conn, "ticket_discoveries"):
        add_columns_if_missing(
            conn,
            "ticket_discoveries",
            {
                "own_work_paths_json": "ALTER TABLE ticket_discoveries ADD COLUMN "
                "own_work_paths_json VARCHAR NOT NULL DEFAULT '[]'",
                "distinct_from_json": "ALTER TABLE ticket_discoveries ADD COLUMN "
                "distinct_from_json VARCHAR NOT NULL DEFAULT '[]'",
                "distinct_reason": "ALTER TABLE ticket_discoveries ADD COLUMN "
                "distinct_reason VARCHAR NOT NULL DEFAULT ''",
            },
        )
    if not table_exists(conn, "finding_occurrences"):
        conn.execute(
            text(
                "CREATE TABLE finding_occurrences ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "ticket_id VARCHAR NOT NULL REFERENCES tickets(id), "
                "agent_run_id VARCHAR REFERENCES agent_runs(id), "
                "source_ticket_id VARCHAR REFERENCES tickets(id), "
                "evidence VARCHAR NOT NULL DEFAULT '', "
                "recorded_by VARCHAR NOT NULL DEFAULT '', "
                "recorded_at DATETIME NOT NULL"
                ")"
            )
        )
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
