"""The provider fallback chain: a workspace column, two run columns, one table.

See `models.domain.provider_fallback_tables`. Every statement guards itself, so
the migration is a no-op on a database that already has it, and a partial build
is completed rather than failed. Existing workspaces read an empty chain, which
keeps today's behaviour exactly.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261206_provider_fallback_chain", after="20261205_workspace_canary_runs")
def m_provider_fallback_chain(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "cli_fallback_chain_json": (
                "ALTER TABLE workspaces ADD COLUMN cli_fallback_chain_json VARCHAR "
                "NOT NULL DEFAULT '[]'"
            ),
        },
    )
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "fallback_from_adapter": (
                "ALTER TABLE agent_runs ADD COLUMN fallback_from_adapter VARCHAR "
                "NOT NULL DEFAULT ''"
            ),
            "fallback_to_adapter": (
                "ALTER TABLE agent_runs ADD COLUMN fallback_to_adapter VARCHAR NOT NULL DEFAULT ''"
            ),
            "fallback_cause": "ALTER TABLE agent_runs ADD COLUMN fallback_cause VARCHAR",
        },
    )
    if not table_exists(conn, "provider_unavailability"):
        conn.execute(
            text(
                "CREATE TABLE provider_unavailability ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
                "adapter VARCHAR NOT NULL, "
                "cause VARCHAR NOT NULL DEFAULT 'usage_limit', "
                "reset_at DATETIME, "
                "detail VARCHAR NOT NULL DEFAULT '', "
                "recorded_at DATETIME NOT NULL, "
                "recorded_run_id VARCHAR NOT NULL DEFAULT '', "
                "cleared_at DATETIME, "
                "cleared_by VARCHAR NOT NULL DEFAULT '', "
                "CONSTRAINT uq_provider_unavailability_adapter UNIQUE (workspace_id, adapter)"
                ")"
            )
        )
    if not index_exists(conn, "ix_provider_unavailability_workspace_id"):
        conn.execute(
            text(
                "CREATE INDEX ix_provider_unavailability_workspace_id "
                "ON provider_unavailability (workspace_id)"
            )
        )
