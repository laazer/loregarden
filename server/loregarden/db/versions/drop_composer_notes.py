"""Drop two tables no row was ever kept in.

`composer_notes` held the chat composer's saved notes. On the live database on
2026-12-22 it had no rows; the operator chose to remove the feature, and its
route, service and client went with this migration.

`land_verification_reports` has no model, writer or reader in this tree: a
branch build's `create_all` made it, and nothing landed that uses it. It also
had no rows.

Their indexes go with them. Idempotent: a rerun, or a database that never had
them, drops nothing.
"""

from __future__ import annotations

from loregarden.db.versions import migration
from sqlalchemy import Connection, text

DROPPED_TABLES = ("composer_notes", "land_verification_reports")


@migration("20261222_drop_composer_notes", after="20261222_ticket_waits")
def m_drop_composer_notes(conn: Connection) -> None:
    for table in DROPPED_TABLES:
        conn.execute(text(f'DROP TABLE IF EXISTS "{table}"'))
