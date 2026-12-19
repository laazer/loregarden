"""A canary row keeps its own diagnosis, and counts its transient retry.

See `models.domain.canary_tables.WorkspaceCanaryRun.diagnosis` and
`transient_retries`. A failed canary's tickets used to stay for diagnosis, and
21 of them sat blocked with pending cards (nights 12-10 to 12-19); the row now
carries what they would have told a person, so the tickets can go. Not
backfilled here: the settle pass writes each existing failure's diagnosis from
its tickets before it purges them.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261219_canary_diagnosis", after="20261218_ticket_plans")
def m_canary_diagnosis(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspace_canary_runs",
        {
            "diagnosis": (
                "ALTER TABLE workspace_canary_runs ADD COLUMN diagnosis VARCHAR NOT NULL DEFAULT ''"
            ),
            "transient_retries": (
                "ALTER TABLE workspace_canary_runs "
                "ADD COLUMN transient_retries INTEGER NOT NULL DEFAULT 0"
            ),
        },
    )
