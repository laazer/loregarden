"""Whether a run's finding was observed live or reasoned from code (`services.finding_triage`).

Adds `ticket_discoveries.observed` and `.observation`. Nothing is backfilled: a
row filed before the question was asked says nothing either way, which NULL
records, and those findings keep the placement they were filed with.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261218_finding_observation", after="20261217_finding_split_scope")
def m_finding_observation(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "ticket_discoveries",
        {
            "observed": "ALTER TABLE ticket_discoveries ADD COLUMN observed BOOLEAN",
            "observation": "ALTER TABLE ticket_discoveries ADD COLUMN "
            "observation VARCHAR NOT NULL DEFAULT ''",
        },
    )
