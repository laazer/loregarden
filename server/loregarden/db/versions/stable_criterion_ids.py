"""Acceptance criteria get stable ids, and settlements are keyed by them.

Adds `tickets.criterion_ids_json` and `criterion_settlements.criterion_id`,
gives every ticket's criteria their ids (`services.criterion_ids`), and points
each settlement at the criterion whose text it proved. A settlement whose text
the ticket no longer carries keeps a null id: it answered for a criterion that
was reworded or removed before ids existed, and nothing can say which.
"""

from __future__ import annotations

import json

from loregarden.db.migration_utils import add_columns_if_missing, table_columns, table_exists
from loregarden.db.versions import migration
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_ids import assign_ids, load_ids
from sqlalchemy import Connection, text


@migration("20261220_stable_criterion_ids", after="20261219_ticket_scoper_rules_merged")
def m_stable_criterion_ids(conn: Connection) -> None:
    if not table_exists(conn, "tickets"):
        return
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "criterion_ids_json": (
                "ALTER TABLE tickets ADD COLUMN criterion_ids_json VARCHAR NOT NULL DEFAULT '[]'"
            )
        },
    )
    has_settlements = table_exists(conn, "criterion_settlements")
    if has_settlements:
        add_columns_if_missing(
            conn,
            "criterion_settlements",
            {"criterion_id": "ALTER TABLE criterion_settlements ADD COLUMN criterion_id VARCHAR"},
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_criterion_settlements_criterion_id "
                "ON criterion_settlements (criterion_id)"
            )
        )
    if "acceptance_criteria_json" not in table_columns(conn, "tickets"):
        # A schema older than criteria: a later migration adds them, and the guard
        # gives them ids the first time each ticket is written.
        return
    rows = conn.execute(
        text(
            "SELECT id, acceptance_criteria_json, criterion_ids_json FROM tickets "
            "WHERE acceptance_criteria_json NOT IN ('', '[]')"
        )
    ).fetchall()
    id_of: dict[tuple[str, str], str] = {}
    for ticket_id, raw_criteria, raw_ids in rows:
        texts = load_criteria(raw_criteria)
        stored = load_ids(raw_ids)
        ids = (
            stored
            if len(stored) == len(texts)
            else assign_ids(texts, before_texts=[], before_ids=[])
        )
        if ids != stored:
            conn.execute(
                text("UPDATE tickets SET criterion_ids_json = :ids WHERE id = :id"),
                {"ids": json.dumps(ids), "id": ticket_id},
            )
        id_of.update({(ticket_id, t): cid for cid, t in zip(ids, texts, strict=True)})
    if has_settlements:
        _point_settlements(conn, id_of)


def _point_settlements(conn: Connection, id_of: dict[tuple[str, str], str]) -> None:
    """Each settlement whose ticket still carries its text gets that criterion's id."""
    unkeyed = conn.execute(
        text(
            "SELECT id, ticket_id, criterion FROM criterion_settlements WHERE criterion_id IS NULL"
        )
    ).fetchall()
    for row_id, ticket_id, criterion in unkeyed:
        cid = id_of.get((ticket_id, criterion))
        if cid:
            conn.execute(
                text("UPDATE criterion_settlements SET criterion_id = :cid WHERE id = :id"),
                {"cid": cid, "id": row_id},
            )
