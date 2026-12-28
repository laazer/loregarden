"""The `ticket_waits` table, and a wait for every ticket already parked.

See `models.domain.wait_tables`. Every ticket parked before this migration was
parked with nothing but the state (lg-living-map-3460). Each one gets a
`person` wait whose reason says so, because a person parked it and only a
person knows what it waits for. The Waiting page shows these with a
"not recorded" reason until someone edits them. The same repair runs as an
invariant (`ticket_wait_invariant.PARKED_TICKETS_HAVE_AN_OPEN_WAIT`), so a ticket parked
by a build older than this one is caught too.

`ix_ticket_waits_open_ticket` is the point of the migration, not decoration:
a partial unique index is what keeps a ticket to one open wait. A
`unique=True` that never reached a migration leaves the model looking right and
two open waits in the table.

Each statement guards itself, so the migration is a no-op on a database that
already has the table, and a partial build is completed rather than failed.
"""

from __future__ import annotations

from uuid import uuid4

from loregarden.db.migration_utils import index_exists, table_columns, table_exists
from loregarden.db.versions import migration
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.wait_tables import UNRECORDED_WAIT_REASON
from sqlalchemy import Connection, text

_INDEXES = {
    "ix_ticket_waits_open_ticket": (
        "CREATE UNIQUE INDEX ix_ticket_waits_open_ticket ON ticket_waits (ticket_id) "
        "WHERE settled_at IS NULL"
    ),
    "ix_ticket_waits_open_wake_at": (
        "CREATE INDEX ix_ticket_waits_open_wake_at ON ticket_waits (wake_at) "
        "WHERE settled_at IS NULL"
    ),
    "ix_ticket_waits_ticket_id": "CREATE INDEX ix_ticket_waits_ticket_id ON ticket_waits (ticket_id)",
    "ix_ticket_waits_waits_for_ticket_id": (
        "CREATE INDEX ix_ticket_waits_waits_for_ticket_id ON ticket_waits (waits_for_ticket_id)"
    ),
}


@migration("20261222_ticket_waits", after="20261222_admission_rule_in_prompt")
def m_ticket_waits(conn: Connection) -> None:
    if not table_exists(conn, "ticket_waits"):
        conn.execute(
            text(
                "CREATE TABLE ticket_waits ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "ticket_id VARCHAR NOT NULL REFERENCES tickets(id), "
                "kind VARCHAR(8) NOT NULL, "
                "reason VARCHAR NOT NULL, "
                "wake_at DATETIME, "
                "waits_for_ticket_id VARCHAR REFERENCES tickets(id), "
                "created_by VARCHAR NOT NULL, "
                "created_at DATETIME NOT NULL, "
                "settled_at DATETIME, "
                "settled_how VARCHAR(7)"
                ")"
            )
        )
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
    _backfill_parked(conn)


def _backfill_parked(conn: Connection) -> None:
    """Give each parked ticket with no open wait a `person` wait saying none was recorded."""
    if "state" not in table_columns(conn, "tickets"):
        # A chain replayed from an older or partial schema has no ticket states yet,
        # so it has no parked ticket to give a wait.
        return
    unwaited = conn.execute(
        text(
            "SELECT t.id FROM tickets t WHERE t.state = 'parked' AND NOT EXISTS ("
            "SELECT 1 FROM ticket_waits w WHERE w.ticket_id = t.id AND w.settled_at IS NULL)"
        )
    ).scalars()
    now = utcnow().replace(tzinfo=None)
    for ticket_id in list(unwaited):
        conn.execute(
            text(
                "INSERT INTO ticket_waits (id, ticket_id, kind, reason, created_by, created_at) "
                "VALUES (:id, :ticket_id, 'person', :reason, 'migration', :created_at)"
            ),
            {
                "id": str(uuid4()),
                "ticket_id": ticket_id,
                "reason": UNRECORDED_WAIT_REASON,
                "created_at": now,
            },
        )
