"""`orchestration_runs.yielded_slot_number`: the lane a capacity waiter gave back.

lg-carry-product-3560. A run waiting for a host or docker capacity lease releases
its execution lane for the duration (`capacity/lane_yield.py`) and takes one back
on the grant. This column records which lane it left, for two readers: the
re-claim's preferred lane, and `parallel_queue.tickets_holding_lanes`, which
five admission/takeover/healing sites ask whether a ticket is already in the
pool. Two of those branch on the truthiness of its list, so a yielded run has to
answer with a lane number there or lg-workflow-integrity-645's two-driver defect
re-opens.

NULL, not 0. Null is "this run is not between lanes" — the normal state for every
row that exists when this migration runs, and for every run that holds its lane
or holds none. A default of 0 would read as lane zero to the `is not None` test
the detector and the reader both make.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled out again in the decorator below: the shared-database guard reads
#: this package's SOURCE to decide which migrations `origin/main` ships, and it
#: only sees a string literal.
MIGRATION_ID = "20270101_yielded_lane_on_orchestration_runs"


@migration("20270101_yielded_lane_on_orchestration_runs", after="20261231_late_findings_defer")
def m_yielded_lane_on_orchestration_runs(conn: Connection) -> None:
    """Add the nullable lane column, guarded so a replay is a no-op."""
    if not table_exists(conn, "orchestration_runs"):
        return
    add_columns_if_missing(
        conn,
        "orchestration_runs",
        {
            "yielded_slot_number": "ALTER TABLE orchestration_runs ADD COLUMN yielded_slot_number INTEGER"
        },
    )
