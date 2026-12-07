"""The two columns a conceptual piece's resolution writes (design 2.1, stage 2).

Additive and nullable/blank-defaulted. There is nothing to backfill either from:
the hold this ticket adds is a named refusal, not a repair, so the ~2,200 open
rows that carry no baseline and no validation reference keep carrying none. A
`NOT NULL DEFAULT 0` baseline would instead claim every one of them had been
resolved with a zero-cycle estimate.

`estimate_low_cycles` / `estimate_high_cycles` are deliberately untouched: the
baseline is a snapshot taken from inside the range, and the range stays so the
original uncertainty remains auditable when actual cycles are compared against
the baseline.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection

_COLUMNS = {
    "baseline_estimate_cycles": ("ALTER TABLE tickets ADD COLUMN baseline_estimate_cycles INTEGER"),
    "validation_reference_json": (
        "ALTER TABLE tickets ADD COLUMN validation_reference_json VARCHAR NOT NULL DEFAULT ''"
    ),
}


@migration("20261203_runnable_start_hold", after="20261201_ticket_work_model")
def m_runnable_start_hold(conn: Connection) -> None:
    if not table_exists(conn, "tickets"):
        return
    add_columns_if_missing(conn, "tickets", _COLUMNS)
