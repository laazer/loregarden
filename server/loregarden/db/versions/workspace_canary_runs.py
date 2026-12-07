"""The nightly canary's record: one row per workspace per night.

See `models.domain.canary_tables`. Starts empty. Each statement guards itself,
so the migration is a no-op on a database that already has the table or any of
its indexes, and a partial build is completed rather than failed.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_INDEXES = {
    "ix_workspace_canary_runs_workspace_id": (
        "CREATE INDEX ix_workspace_canary_runs_workspace_id ON workspace_canary_runs (workspace_id)"
    ),
    "ix_workspace_canary_runs_status": (
        "CREATE INDEX ix_workspace_canary_runs_status ON workspace_canary_runs (status)"
    ),
    "ix_workspace_canary_runs_canary_root_ticket_id": (
        "CREATE INDEX ix_workspace_canary_runs_canary_root_ticket_id "
        "ON workspace_canary_runs (canary_root_ticket_id)"
    ),
    "ix_workspace_canary_runs_canary_ticket_id": (
        "CREATE INDEX ix_workspace_canary_runs_canary_ticket_id "
        "ON workspace_canary_runs (canary_ticket_id)"
    ),
}


@migration("20261205_workspace_canary_runs", after="20261204_merge_queue_stop_reason")
def m_workspace_canary_runs(conn: Connection) -> None:
    if not table_exists(conn, "workspace_canary_runs"):
        conn.execute(
            text(
                "CREATE TABLE workspace_canary_runs ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
                "night VARCHAR NOT NULL, "
                "status VARCHAR NOT NULL DEFAULT 'running', "
                "failed_at VARCHAR NOT NULL DEFAULT '', "
                "failed_stage VARCHAR NOT NULL DEFAULT '', "
                "cause VARCHAR NOT NULL DEFAULT '', "
                "canary_root_ticket_id VARCHAR NOT NULL DEFAULT '', "
                "canary_ticket_id VARCHAR NOT NULL DEFAULT '', "
                "canary_ticket_external_id VARCHAR NOT NULL DEFAULT '', "
                "runs INTEGER NOT NULL DEFAULT 0, "
                "measured_runs INTEGER NOT NULL DEFAULT 0, "
                "total_tokens INTEGER, "
                "wall_seconds FLOAT, "
                "started_at DATETIME NOT NULL, "
                "finished_at DATETIME, "
                "purged_at DATETIME, "
                "purge_error VARCHAR NOT NULL DEFAULT '', "
                "CONSTRAINT uq_workspace_canary_night UNIQUE (workspace_id, night)"
                ")"
            )
        )
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
