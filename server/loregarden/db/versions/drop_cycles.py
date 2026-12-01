"""Drop the dead Cycle sprint model and ``tickets.cycle_id``.

The ``cycles`` table held one bootstrap row forever; ``tickets.cycle_id`` pointed
at it from at most 13 bootstrap tickets; nothing read either. Sprint time boxes
live as sprint initiatives. Remaining "cycle" wording (dependency cycles, merge
queue "next cycle", ``pr_cycle``) is ordinary English and stays.

Safety contract — checked before any DDL:

- ``cycles`` rows, when the table exists, must be a subset of the bootstrap id
  ``cc827afa-d0e7-4e03-9705-a1a5f4017297``. Extra rows raise ``RuntimeError``
  naming their count.
- Every non-null ``tickets.cycle_id`` (when the column exists) must equal that
  bootstrap id, and the non-null count must be ``<= 13``. Unexpected values
  (including orphans and empty strings) and counts above 13 each raise
  ``RuntimeError`` naming the offending count.
- On success: rebuild ``tickets`` without ``cycle_id`` (FK + index make
  ``ALTER DROP COLUMN`` fail), re-add ``ck_tickets_workspace_binding``, then
  ``DROP TABLE IF EXISTS cycles``. Idempotent when both are already gone;
  handles the fresh-DB path where frozen ``_m_ticket_columns`` re-adds a bare
  ``cycle_id`` with no ``cycles`` table.
"""

from __future__ import annotations

from loregarden.db.migration_utils import rebuild_without_column, table_columns, table_exists
from loregarden.db.migrations_ticket_workspace import CHECK_EXPR, CHECK_NAME
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

BOOTSTRAP_CYCLE_ID = "cc827afa-d0e7-4e03-9705-a1a5f4017297"
MAX_BOOTSTRAP_REFS = 13


def _precheck(conn: Connection) -> None:
    """Refuse unexpected data before any schema change."""
    if table_exists(conn, "cycles"):
        extra = conn.execute(
            text("SELECT COUNT(*) FROM cycles WHERE id != :bid"),
            {"bid": BOOTSTRAP_CYCLE_ID},
        ).scalar_one()
        if extra:
            raise RuntimeError(
                f"drop_cycles refused: cycles holds {extra} row(s) besides the "
                f"bootstrap id {BOOTSTRAP_CYCLE_ID}"
            )

    if "cycle_id" not in table_columns(conn, "tickets"):
        return

    unexpected = conn.execute(
        text("SELECT COUNT(*) FROM tickets WHERE cycle_id IS NOT NULL AND cycle_id != :bid"),
        {"bid": BOOTSTRAP_CYCLE_ID},
    ).scalar_one()
    if unexpected:
        raise RuntimeError(
            f"drop_cycles refused: {unexpected} ticket(s) have a non-null "
            f"cycle_id other than the bootstrap id {BOOTSTRAP_CYCLE_ID}"
        )

    total = conn.execute(
        text("SELECT COUNT(*) FROM tickets WHERE cycle_id IS NOT NULL")
    ).scalar_one()
    if total > MAX_BOOTSTRAP_REFS:
        raise RuntimeError(
            f"drop_cycles refused: {total} ticket(s) still reference a cycle_id "
            f"(max allowed is {MAX_BOOTSTRAP_REFS})"
        )


@migration("20261201_drop_cycles", after="20261201_ticket_work_model")
def m_drop_cycles(conn: Connection) -> None:
    if not table_exists(conn, "tickets"):
        return

    _precheck(conn)

    cols = table_columns(conn, "tickets")
    if "cycle_id" in cols:
        # PRAGMA table_info drops CHECKs; re-add only when the columns it
        # names exist. Old-schema upgrade fixtures never got workspace_id
        # (create_all owns it), so inventing the CHECK there fails CREATE.
        extra = (
            [f'CONSTRAINT "{CHECK_NAME}" CHECK ({CHECK_EXPR})'] if "workspace_id" in cols else None
        )
        rebuild_without_column(
            conn,
            "tickets",
            "cycle_id",
            extra_constraints=extra,
        )

    conn.execute(text("DROP TABLE IF EXISTS cycles"))
