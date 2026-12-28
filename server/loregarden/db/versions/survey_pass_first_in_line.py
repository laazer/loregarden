"""Review now marks the pass it queued, not its source (`lg-reference-sources-3218`).

`survey_passes.first_in_line` replaces setting `survey_sources.priority` to 0,
which nothing reset: every later pass on such a source went first too, for good.
Every source below priority 1 is put back at the default, since Review now was
the only writer of 0 (each of the 13 found on 2026-12-09 had a scoped pass from
it) and enqueue now refuses one. No pass is marked: the passes Review now queued
for them were dispatched long ago.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

#: `survey_tables.DEFAULT_SOURCE_PRIORITY`, frozen as it was when this ran.
_DEFAULT_PRIORITY = 100


@migration(
    "20261209_survey_pass_first_in_line",
    after="20261209_gatekeepers_may_write_a_findings_test",
)
def m_survey_pass_first_in_line(conn: Connection) -> None:
    if not table_exists(conn, "survey_passes"):
        return
    add_columns_if_missing(
        conn,
        "survey_passes",
        {
            "first_in_line": (
                "ALTER TABLE survey_passes ADD COLUMN first_in_line BOOLEAN NOT NULL DEFAULT 0"
            )
        },
    )
    if table_exists(conn, "survey_sources"):
        conn.execute(
            text("UPDATE survey_sources SET priority = :default WHERE priority < 1"),
            {"default": _DEFAULT_PRIORITY},
        )
