"""The table a running landing is recorded in. See `models.domain.landing_claim_tables`.

It starts empty: before it, a landing left no durable trace, so there is
nothing to backfill. Guarded, so it is a no-op on a database that has it.

`services.landing_claims.queued_landings_hold_their_claim` reads this
migration's own `schema_migrations.applied_at` as its floor — a landing in
flight when this ran holds no row by construction — so the id is load-bearing.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20270102_ticket_landing_claims", after="20270101_yielded_lane_on_orchestration_runs")
def m_ticket_landing_claims(conn: Connection) -> None:
    if table_exists(conn, "ticket_landing_claims"):
        return
    conn.execute(
        text(
            "CREATE TABLE ticket_landing_claims ("
            "ticket_id VARCHAR NOT NULL PRIMARY KEY REFERENCES tickets(id), "
            "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
            "holder_pid INTEGER NOT NULL, "
            "started_at DATETIME NOT NULL, "
            "holder_label VARCHAR NOT NULL DEFAULT ''"
            ")"
        )
    )
