"""Where a ticket was imported from (`services.tickets.ticket_import_service`).

`source_ref` is the absolute path of the source file one import created a
ticket from, so the import's result step can say what each file is now
represented by and the ticket itself carries the provenance link.

Starts empty for every row. It is not back-filled: nothing read the column
before it existed, so there is no source path left to recover for a ticket
imported earlier.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261212_ticket_source_ref", after="20261212_initiative_drive")
def m_ticket_source_ref(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "tickets",
        {"source_ref": "ALTER TABLE tickets ADD COLUMN source_ref VARCHAR NOT NULL DEFAULT ''"},
    )
