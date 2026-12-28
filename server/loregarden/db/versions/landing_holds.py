"""The table a landing failure waits in while the machine can still fix it.

See `models.domain.landing_hold_tables`. It starts empty: a failure from before
it has a card, and that card stands. Guarded, so it is a no-op on a database
that already has the table.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261226_landing_holds", after="20261219_tree_publish_claim_lease")
def m_landing_holds(conn: Connection) -> None:
    if table_exists(conn, "landing_holds"):
        return
    conn.execute(
        text(
            "CREATE TABLE landing_holds ("
            "root_id VARCHAR NOT NULL PRIMARY KEY REFERENCES tickets(id), "
            "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
            "source VARCHAR(11) NOT NULL, "
            "action VARCHAR(6) NOT NULL, "
            "branch VARCHAR NOT NULL, "
            "tip VARCHAR NOT NULL, "
            "entry_id VARCHAR NOT NULL DEFAULT '', "
            "detail VARCHAR NOT NULL, "
            "failing VARCHAR NOT NULL DEFAULT '', "
            "files_json VARCHAR NOT NULL DEFAULT '[]', "
            "tries INTEGER NOT NULL DEFAULT 0, "
            "first_at DATETIME NOT NULL, "
            "due_at DATETIME NOT NULL"
            ")"
        )
    )
