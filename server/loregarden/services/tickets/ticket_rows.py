"""Delete tickets and every row the schema says belongs to them.

The rows are found by walking the schema's own foreign keys, never a hand list:
a list of owned tables goes stale with the next table that names a ticket, and
the delete is then refused by the foreign key it missed. Both deleters use it,
`TicketService.delete_ticket` and the canary purge (`canary_purge`).
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass

from loregarden.db.session import driver_transaction_open
from loregarden.services.friction.loop_cleanup import drop_loops_without_evidence
from sqlalchemy import Column, ColumnClause, Integer, Table, literal_column, text, update
from sqlalchemy import delete as sql_delete
from sqlalchemy import select as sql_select
from sqlmodel import Session, SQLModel

#: Bound parameters per statement, well under SQLite's variable limit.
_CHUNK = 500
_TICKETS = "tickets"
_EVIDENCE = "friction_evidence"
#: SQLite's implicit row id: one identity for every table, whatever its key.
_ROWID: ColumnClause[int] = literal_column("rowid", Integer)


def _references() -> dict[str, list[tuple[Table, Column, Column]]]:
    """Referenced table name -> (referencing table, its column, the column it names)."""
    refs: dict[str, list[tuple[Table, Column, Column]]] = defaultdict(list)
    for table in SQLModel.metadata.sorted_tables:
        for fk in table.foreign_keys:
            refs[fk.column.table.name].append((table, fk.parent, fk.column))
    return refs


def _chunks(values: Iterable, size: int = _CHUNK) -> Iterable[list]:
    batch: list = []
    for value in values:
        batch.append(value)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def _values(session: Session, table: Table, column: Column, rowids: set[int]) -> set:
    found: set = set()
    for batch in _chunks(rowids):
        found.update(
            session.connection()
            .execute(sql_select(table.c[column.name]).where(_ROWID.in_(batch)))
            .scalars()
        )
    found.discard(None)
    return found


def _rowids(session: Session, table: Table, column: Column, values: set) -> set[int]:
    found: set[int] = set()
    for batch in _chunks(values):
        found.update(
            session.connection()
            .execute(sql_select(_ROWID).select_from(table).where(table.c[column.name].in_(batch)))
            .scalars()
        )
    return found


@dataclass
class _Plan:
    deletes: dict[str, set[int]]
    #: (table, column, values): references to null out instead of deleting.
    nulls: list[tuple[Table, Column, set]]


def _plan(session: Session, ticket_ids: list[str]) -> _Plan:
    """Every row to delete, and every reference to clear, for ``ticket_ids``.

    - A row naming a deleted ticket in its ``ticket_id`` is the ticket's own: deleted.
    - A row naming a deleted row through a NOT NULL column cannot outlive it: deleted.
    - A row naming one through any other nullable column is somebody else's (a
      lane's ``current_run_id``, a chat's ``feature_ticket_id``, a survey's
      ``carrier_ticket_id``): the reference is cleared.
    - Another *ticket* is never deleted: a ticket filed from a deleted one's run keeps
      its row with the reference cleared, and a NOT NULL one refuses the purge.
    """
    refs = _references()
    tickets = SQLModel.metadata.tables[_TICKETS]
    plan = _Plan(deletes=defaultdict(set), nulls=[])
    queue: deque[tuple[Table, set[int]]] = deque(
        [(tickets, _rowids(session, tickets, tickets.c.id, set(ticket_ids)))]
    )
    while queue:
        table, rowids = queue.popleft()
        new = rowids - plan.deletes[table.name]
        if not new:
            continue
        plan.deletes[table.name] |= new
        for child, column, referenced in refs[table.name]:
            values = _values(session, table, referenced, new)
            if not values:
                continue
            if child.name == _TICKETS:
                if not column.nullable:
                    raise ValueError(
                        f"tickets.{column.name} names a deleted ticket and cannot be cleared"
                    )
                plan.nulls.append((child, column, values))
            elif not column.nullable or (table.name == _TICKETS and column.name == "ticket_id"):
                queue.append((child, _rowids(session, child, column, values)))
            else:
                plan.nulls.append((child, column, values))
    return plan


def purge_ticket_rows(session: Session, ticket_ids: list[str]) -> None:
    """Delete ``ticket_ids`` and every row the schema says belongs to them, atomically.

    Foreign keys are deferred to the commit (``PRAGMA defer_foreign_keys``, which
    SQLite resets at every commit or rollback), so the delete order inside the
    transaction does not matter and a row the plan missed fails the commit
    instead of being left dangling. Raises on that failure, rolled back.
    """
    if not ticket_ids:
        return
    session.flush()
    try:
        connection = session.connection()
        # pysqlite opens its transaction lazily, at the first DML, and the pragma
        # only lasts as long as the transaction it is set in: set outside one, it
        # is gone before the first DELETE.
        if not driver_transaction_open(connection):
            connection.exec_driver_sql("BEGIN")
        connection.execute(text("PRAGMA defer_foreign_keys = ON"))
        plan = _plan(session, ticket_ids)
        deleted = plan.deletes
        tickets = SQLModel.metadata.tables[_TICKETS]
        doomed_tickets = deleted.get(_TICKETS, set())
        for table, column, values in plan.nulls:
            for batch in _chunks(values):
                statement = update(table).where(table.c[column.name].in_(batch))
                if table is tickets:
                    statement = statement.where(_ROWID.not_in(list(doomed_tickets)))
                session.connection().execute(statement.values({column.name: None}))
        # A friction loop names no ticket, so the walk never reaches it: drop the
        # loops whose evidence this purge empties, or they outlive every filing.
        evidence = SQLModel.metadata.tables[_EVIDENCE]
        emptied_loops = _values(
            session, evidence, evidence.c.loop_id, deleted.get(_EVIDENCE, set())
        )
        for name, rowids in deleted.items():
            table = SQLModel.metadata.tables[name]
            for batch in _chunks(rowids):
                session.connection().execute(sql_delete(table).where(_ROWID.in_(batch)))
        drop_loops_without_evidence(session, emptied_loops)
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.expire_all()
