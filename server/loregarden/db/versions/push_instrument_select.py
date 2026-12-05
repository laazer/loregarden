"""The tests a push command's instrument runs over, as a selection, not prose.

`instrument_for` said why; nothing read it, and the choice of tests stayed in
each workspace's runner script. `instrument_select` is the choice itself, handed
to the command at push time. Additive; empty on an existing row means no
selection recorded, which the wrapper reports.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261129_push_instrument_select", after="20261129_push_footprints")
def m_push_instrument_select(conn: Connection) -> None:
    if not table_exists(conn, "workspace_push_footprints"):
        return
    add_columns_if_missing(
        conn,
        "workspace_push_footprints",
        {
            "instrument_select": (
                "ALTER TABLE workspace_push_footprints "
                "ADD COLUMN instrument_select VARCHAR NOT NULL DEFAULT ''"
            ),
        },
    )
