"""The weekly intervention review's run record (`intervention_review_tables`).

Nothing is backfilled: a row is written by each review, and none ran before this.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261205_intervention_review_runs", after="20261205_intervention_guard_links")
def m_intervention_review_runs(conn: Connection) -> None:
    if not table_exists(conn, "intervention_review_runs"):
        conn.execute(
            text(
                "CREATE TABLE intervention_review_runs ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
                "since DATETIME NOT NULL, "
                "until DATETIME NOT NULL, "
                "outcome VARCHAR(17) NOT NULL, "
                "cause VARCHAR(16), "
                "cause_count INTEGER NOT NULL DEFAULT 0, "
                "cause_tickets INTEGER NOT NULL DEFAULT 0, "
                "interventions INTEGER NOT NULL DEFAULT 0, "
                "finished_tickets INTEGER NOT NULL DEFAULT 0, "
                "ticket_id VARCHAR REFERENCES tickets(id), "
                "detail VARCHAR NOT NULL DEFAULT '', "
                "created_at DATETIME NOT NULL"
                ")"
            )
        )
    if not index_exists(conn, "ix_intervention_review_runs_workspace"):
        conn.execute(
            text(
                "CREATE INDEX ix_intervention_review_runs_workspace "
                "ON intervention_review_runs (workspace_id, created_at)"
            )
        )
