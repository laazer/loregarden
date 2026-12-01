"""The derived work model's fields on a ticket (design 2.1, stage 1).

Additive and behaviour-neutral: nothing reads these columns yet. The backfill
reproduces today's types and landing, and runs once, when `kind` is first added;
every later run (the suite applies each migration twice) leaves hand edits alone.

Literals are frozen here on purpose: a migration states what the data was, not
what the enums say now.
"""

from __future__ import annotations

import logging

from loregarden.db.migration_utils import add_columns_if_missing, table_columns, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)

_COLUMNS = {
    "kind": "ALTER TABLE tickets ADD COLUMN kind VARCHAR NOT NULL DEFAULT 'build'",
    "is_conceptual": "ALTER TABLE tickets ADD COLUMN is_conceptual INTEGER NOT NULL DEFAULT 0",
    "is_integration_point": (
        "ALTER TABLE tickets ADD COLUMN is_integration_point INTEGER NOT NULL DEFAULT 0"
    ),
    "is_theme": "ALTER TABLE tickets ADD COLUMN is_theme INTEGER NOT NULL DEFAULT 0",
    "estimate_low_cycles": "ALTER TABLE tickets ADD COLUMN estimate_low_cycles INTEGER",
    "estimate_high_cycles": "ALTER TABLE tickets ADD COLUMN estimate_high_cycles INTEGER",
    "risk_cause": "ALTER TABLE tickets ADD COLUMN risk_cause VARCHAR NOT NULL DEFAULT ''",
    "risk_effect": "ALTER TABLE tickets ADD COLUMN risk_effect VARCHAR NOT NULL DEFAULT ''",
    "risk_impact": "ALTER TABLE tickets ADD COLUMN risk_impact VARCHAR NOT NULL DEFAULT ''",
}

# A landing-tree root (services/tree_root.subtree_root ends its walk at no parent,
# an initiative, or a parent row that does not exist) with at least one child.
_FLAG_INTEGRATION_POINTS = """
UPDATE tickets SET is_integration_point = 1
WHERE work_item_type <> 'initiative'
  AND EXISTS (SELECT 1 FROM tickets c WHERE c.parent_ticket_id = tickets.id)
  AND (
    parent_ticket_id IS NULL
    OR NOT EXISTS (SELECT 1 FROM tickets p WHERE p.id = tickets.parent_ticket_id)
    OR EXISTS (
      SELECT 1 FROM tickets p
      WHERE p.id = tickets.parent_ticket_id AND p.work_item_type = 'initiative'
    )
  )
"""

# UNION, not UNION ALL: a parent cycle yields no new row, so the walk terminates.
_SPANNING_ROOTS = """
WITH RECURSIVE sub(root, id, ws) AS (
  SELECT id, id, workspace_id FROM tickets WHERE is_integration_point = 1
  UNION
  SELECT sub.root, t.id, t.workspace_id FROM tickets t JOIN sub ON t.parent_ticket_id = sub.id
)
SELECT COUNT(*) FROM (
  SELECT root FROM sub GROUP BY root HAVING COUNT(DISTINCT ws) > 1
)
"""


def _count(conn: Connection, sql: str) -> int:
    return conn.execute(text(sql)).scalar_one()


def _log_backfill_counts(conn: Connection, *, spanning_possible: bool) -> None:
    by_type = conn.execute(
        text(
            "SELECT work_item_type, COUNT(*) FROM tickets "
            "WHERE is_integration_point = 1 GROUP BY work_item_type ORDER BY work_item_type"
        )
    ).fetchall()
    logger.info(
        "work model backfill: kind=fix %d, kind=build %d, is_integration_point=true %d "
        "(by work_item_type: %s), integration_point_roots_spanning_workspaces=%d",
        _count(conn, "SELECT COUNT(*) FROM tickets WHERE kind = 'fix'"),
        _count(conn, "SELECT COUNT(*) FROM tickets WHERE kind = 'build'"),
        _count(conn, "SELECT COUNT(*) FROM tickets WHERE is_integration_point = 1"),
        ", ".join(f"{wtype}={n}" for wtype, n in by_type) or "none",
        # A table with no workspace column (the oldest schemas) cannot span any.
        _count(conn, _SPANNING_ROOTS) if spanning_possible else 0,
    )


@migration("20261201_ticket_work_model", after="20261129_push_instrument_select")
def m_ticket_work_model(conn: Connection) -> None:
    if not table_exists(conn, "tickets"):
        return
    first_run = "kind" not in table_columns(conn, "tickets")
    add_columns_if_missing(conn, "tickets", _COLUMNS)
    if not first_run:
        return
    # The oldest schemas lack the type/parent/workspace columns; an earlier
    # migration adds them, and this table then has nothing to backfill from.
    columns = table_columns(conn, "tickets")
    if "work_item_type" not in columns:
        return
    conn.execute(text("UPDATE tickets SET kind = 'fix' WHERE work_item_type = 'bug'"))
    if "parent_ticket_id" not in columns:
        return
    conn.execute(text(_FLAG_INTEGRATION_POINTS))
    _log_backfill_counts(conn, spanning_possible="workspace_id" in columns)
