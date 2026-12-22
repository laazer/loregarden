"""The table a running tree publish is recorded in. See `models.domain.tree_publish_tables`.

It starts empty: before it, a publish left no durable trace, so there is
nothing to backfill. Guarded, so it is a no-op on a database that has it.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261217_tree_publish_claims", after="20261217_resync_method_skills")
def m_tree_publish_claims(conn: Connection) -> None:
    if table_exists(conn, "tree_publish_claims"):
        return
    conn.execute(
        text(
            "CREATE TABLE tree_publish_claims ("
            "root_id VARCHAR NOT NULL PRIMARY KEY REFERENCES tickets(id), "
            "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
            "server_pid INTEGER NOT NULL, "
            "started_at DATETIME NOT NULL"
            ")"
        )
    )
