"""Friction as data: one row per loop, one per filing of it.

See `models.domain.friction_tables`. Both tables start empty.

`ix_friction_loops_loop_key` is the point of the migration, not decoration: the
service does insert-or-get on that key and SQLite has one writer, so the unique
index plus insert-or-get is the whole concurrency fix for two runs filing the
same loop at once. A `unique=True` that never reached a migration leaves the
model looking right and two rows in the table.

Each statement guards itself, so the migration is a no-op on a database that
already has a table or any of its indexes, and a partial build is completed
rather than failed.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_INDEXES = {
    "ix_friction_loops_loop_key": (
        "CREATE UNIQUE INDEX ix_friction_loops_loop_key ON friction_loops (loop_key)"
    ),
    "ix_friction_loops_role": "CREATE INDEX ix_friction_loops_role ON friction_loops (role)",
    "ix_friction_loops_proposed_owner_workspace": (
        "CREATE INDEX ix_friction_loops_proposed_owner_workspace "
        "ON friction_loops (proposed_owner_workspace)"
    ),
    "ix_friction_evidence_loop_id": (
        "CREATE INDEX ix_friction_evidence_loop_id ON friction_evidence (loop_id)"
    ),
    "ix_friction_evidence_ticket_id": (
        "CREATE INDEX ix_friction_evidence_ticket_id ON friction_evidence (ticket_id)"
    ),
    "ix_friction_evidence_created_at": (
        "CREATE INDEX ix_friction_evidence_created_at ON friction_evidence (created_at)"
    ),
}


@migration("20261215_friction_loops_and_evidence", after="20261215_chat_queued_messages")
def m_friction_loops_and_evidence(conn: Connection) -> None:
    if not table_exists(conn, "friction_loops"):
        conn.execute(
            text(
                "CREATE TABLE friction_loops ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "loop_key VARCHAR NOT NULL, "
                "loop VARCHAR NOT NULL, "
                "role VARCHAR NOT NULL, "
                "proposed_exit VARCHAR NOT NULL, "
                "why_not_earlier VARCHAR NOT NULL DEFAULT '', "
                "outside_judge VARCHAR NOT NULL DEFAULT '', "
                "improvement_metric VARCHAR NOT NULL DEFAULT '', "
                "proposed_owner_workspace VARCHAR NOT NULL, "
                "actionable BOOLEAN NOT NULL DEFAULT 0, "
                "first_seen_at DATETIME NOT NULL, "
                "last_seen_at DATETIME NOT NULL"
                ")"
            )
        )
    if not table_exists(conn, "friction_evidence"):
        conn.execute(
            text(
                "CREATE TABLE friction_evidence ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "loop_id VARCHAR NOT NULL REFERENCES friction_loops(id), "
                "ticket_id VARCHAR NOT NULL REFERENCES tickets(id), "
                "run_id VARCHAR NOT NULL DEFAULT '', "
                "what_was_manual VARCHAR NOT NULL DEFAULT '', "
                "should_the_system_have_handled_it BOOLEAN NOT NULL DEFAULT 0, "
                "disagreement VARCHAR NOT NULL DEFAULT '', "
                "created_at DATETIME NOT NULL"
                ")"
            )
        )
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
