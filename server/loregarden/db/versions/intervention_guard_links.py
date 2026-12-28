"""Which guard ticket a person-resolved intervention ended in (`intervention_guard_tables`).

Nothing is backfilled: a link is written when a person resolves an
intervention, and no resolution before this one wrote one.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_INDEXES = {
    "ix_intervention_guard_links_guard_ticket_id": (
        "CREATE INDEX ix_intervention_guard_links_guard_ticket_id "
        "ON intervention_guard_links (guard_ticket_id)"
    ),
    "ix_intervention_guard_links_cause": (
        "CREATE INDEX ix_intervention_guard_links_cause "
        "ON intervention_guard_links (workspace_id, cause, signature)"
    ),
    "uq_intervention_guard_links_record": (
        "CREATE UNIQUE INDEX uq_intervention_guard_links_record "
        "ON intervention_guard_links (record_id)"
    ),
}


@migration("20261205_intervention_guard_links", after="20261204_merge_queue_stop_reason")
def m_intervention_guard_links(conn: Connection) -> None:
    if not table_exists(conn, "intervention_guard_links"):
        conn.execute(
            text(
                "CREATE TABLE intervention_guard_links ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
                "guard_ticket_id VARCHAR NOT NULL REFERENCES tickets(id), "
                "ticket_id VARCHAR REFERENCES tickets(id), "
                "cause VARCHAR(16) NOT NULL, "
                "signature VARCHAR NOT NULL, "
                "source VARCHAR(8) NOT NULL, "
                "record_id VARCHAR NOT NULL, "
                "detail VARCHAR NOT NULL DEFAULT '', "
                "filed_guard BOOLEAN NOT NULL DEFAULT 0, "
                "created_at DATETIME NOT NULL"
                ")"
            )
        )
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
