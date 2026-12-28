"""The pipeline-input fingerprint on each nightly canary row.

See `services.canary_fingerprint`. Existing rows keep "": no fingerprint, so
none of them is a reason to skip a night, and each workspace runs its next
canary in full.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261219_canary_input_fingerprint", after="20261218_ticket_plans")
def m_canary_input_fingerprint(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspace_canary_runs",
        {
            "input_fingerprint": (
                "ALTER TABLE workspace_canary_runs "
                "ADD COLUMN input_fingerprint VARCHAR NOT NULL DEFAULT ''"
            ),
        },
    )
