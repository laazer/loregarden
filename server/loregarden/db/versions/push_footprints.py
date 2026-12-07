"""Per-command push footprints, and how a held command ended.

`workspace_push_footprints` is what another workspace's pre-push commands
reserve on the host ledger, read at push time. The lease columns record a held
command's exit status and the host reading at its end, which is what classifies
a red as killed by the host rather than as evidence about the code. Additive and
guarded; null on an existing lease means nothing recorded how it ended.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261129_push_footprints", after="20261125_lease_cpu_activity")
def m_push_footprints(conn: Connection) -> None:
    if table_exists(conn, "docker_leases"):
        add_columns_if_missing(
            conn,
            "docker_leases",
            {
                "exit_code": "ALTER TABLE docker_leases ADD COLUMN exit_code INTEGER",
                "host_memory_available_pct": (
                    "ALTER TABLE docker_leases ADD COLUMN host_memory_available_pct FLOAT"
                ),
                "host_load_per_cpu": "ALTER TABLE docker_leases ADD COLUMN host_load_per_cpu FLOAT",
            },
        )
    if table_exists(conn, "workspace_push_footprints"):
        return
    conn.execute(
        text(
            """
            CREATE TABLE workspace_push_footprints (
                id VARCHAR NOT NULL PRIMARY KEY,
                workspace_id VARCHAR NOT NULL REFERENCES workspaces (id),
                command VARCHAR NOT NULL,
                footprint VARCHAR(7) NOT NULL DEFAULT 'heavy',
                cpus FLOAT NOT NULL DEFAULT 0,
                memory_mb INTEGER NOT NULL DEFAULT 0,
                instrument VARCHAR NOT NULL DEFAULT '',
                instrument_for VARCHAR NOT NULL DEFAULT '',
                updated_at DATETIME NOT NULL,
                UNIQUE (workspace_id, command)
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX ix_workspace_push_footprints_workspace_id "
            "ON workspace_push_footprints (workspace_id)"
        )
    )
