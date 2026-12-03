"""Why a ticket's own branch changes nothing by design (lg-carry-product-2918).

A ticket whose deliverable lands in another repository (lg-carry-product-887
created the tinkercg repository and was forbidden any loregarden change) has an
empty branch on purpose, and `work_landed` already holds that as landed. But
the readiness gate read the empty branch as a missing `diff` input and blocked
verify for good. A reason here declares the empty branch; `stage_readiness`
reads it. Starts empty on every ticket, which keeps the gate as it was.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261203_ticket_no_diff_reason", after="20261202_planner_expands_initiative")
def m_ticket_no_diff_reason(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "no_diff_reason": (
                "ALTER TABLE tickets ADD COLUMN no_diff_reason VARCHAR NOT NULL DEFAULT ''"
            )
        },
    )
