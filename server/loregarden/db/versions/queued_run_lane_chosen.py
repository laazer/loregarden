"""`queued_runs.lane_chosen`: whether a person put this entry in its lane.

An entry the server placed waits for any lane; one a person placed waits for
that lane (`lane_takeover`). Rows already waiting default to chosen, because
nothing recorded which they were and moving one a person ordered is the worse
mistake.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261223_queued_run_lane_chosen", after="20261222_drop_composer_notes")
def m_queued_run_lane_chosen(conn: Connection) -> None:
    if not table_exists(conn, "queued_runs"):
        return
    add_columns_if_missing(
        conn,
        "queued_runs",
        {
            "lane_chosen": (
                "ALTER TABLE queued_runs ADD COLUMN lane_chosen BOOLEAN NOT NULL DEFAULT 1"
            )
        },
    )
