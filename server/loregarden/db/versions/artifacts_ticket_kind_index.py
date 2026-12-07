"""An index on artifacts (ticket_id, kind), for "this kind, on these tickets".

The inbox reads each pending approval's review kit as evidence artifacts on its
ticket. With only `ix_artifacts_ticket_id` and `ix_artifacts_kind`, SQLite's
planner chose `kind`, so every read scanned all evidence rows in the database
(2,965 rows and 6 MB on the live database, 2026-12-07) to answer for one ticket.
With both columns indexed together it seeks the tickets it was asked about.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261207_artifacts_ticket_kind_index", after="20261207_type_checks_at_the_boundary")
def m_artifacts_ticket_kind_index(conn: Connection) -> None:
    # A database too old to have `artifacts` gets the index from `create_all`.
    if table_exists(conn, "artifacts") and not index_exists(conn, "ix_artifacts_ticket_id_kind"):
        conn.execute(
            text("CREATE INDEX ix_artifacts_ticket_id_kind ON artifacts (ticket_id, kind)")
        )
