"""Which of its source's scope a split-off ticket carries (`services.finding_split`).

Adds `ticket_discoveries.split_scope`. Nothing is backfilled: a row filed before
the column was a finding, which "" says. The pieces already stranded that way
are re-decided through `loregarden_decide_finding`, each with its reason.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261217_finding_split_scope", after="20261217_finding_intake")
def m_finding_split_scope(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "ticket_discoveries",
        {
            "split_scope": "ALTER TABLE ticket_discoveries ADD COLUMN "
            "split_scope VARCHAR NOT NULL DEFAULT ''",
        },
    )
