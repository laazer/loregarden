"""The two columns the resolution writes: baseline_estimate_cycles and
validation_reference_json.

lg-work-model-2853 binding decisions 5, 6 and 7. The migration is located
through `VERSION_CHAIN` rather than by filename, the way
`test_work_model_migration` does, so these pin the contract and not a path.

Both columns are additive and nullable/blank-defaulted: 2,196 existing rows
have no baseline and no validation reference, and there is nothing to backfill
them from — the hold is a named refusal, not a repair (out_of_scope).
"""

from __future__ import annotations

import inspect
from pathlib import Path

from loregarden.db.migration_utils import table_columns
from loregarden.db.migrations import VERSION_CHAIN
from loregarden.models.domain import Ticket
from sqlalchemy import Connection, text
from sqlmodel import create_engine

NEW_COLUMNS = frozenset({"baseline_estimate_cycles", "validation_reference_json"})
#: Binding decision 7: the anchor this migration forks from. Never re-pointed.
WORK_MODEL_ID = "20261201_ticket_work_model"


def _find_migration():
    for item in VERSION_CHAIN.ordered:
        module = inspect.getmodule(item.migrate)
        source = (
            inspect.getsource(module) if module is not None else inspect.getsource(item.migrate)
        )
        if "baseline_estimate_cycles" in source and "validation_reference_json" in source:
            return item
    raise AssertionError(
        "No versioned migration in server/loregarden/db/versions/ adds "
        "baseline_estimate_cycles and validation_reference_json to tickets"
    )


def _schema_without_the_new_columns(conn: Connection) -> None:
    """`tickets` as it stands after the work-model migration, before this one."""
    conn.execute(text("DROP TABLE IF EXISTS tickets"))
    conn.execute(
        text(
            """
            CREATE TABLE tickets (
                id VARCHAR PRIMARY KEY,
                external_id VARCHAR NOT NULL DEFAULT '',
                title VARCHAR NOT NULL,
                state VARCHAR NOT NULL DEFAULT 'backlog',
                work_item_type VARCHAR NOT NULL DEFAULT 'task',
                parent_ticket_id VARCHAR,
                is_conceptual INTEGER NOT NULL DEFAULT 0,
                estimate_low_cycles INTEGER,
                estimate_high_cycles INTEGER
            )
            """
        )
    )
    conn.execute(
        text(
            "INSERT INTO tickets (id, external_id, title, is_conceptual, "
            "estimate_low_cycles, estimate_high_cycles) "
            "VALUES ('t1', 'lg-a-1', 'A', 1, 2, 5)"
        )
    )


def _engine(tmp_path: Path):
    return create_engine(f"sqlite:///{tmp_path / 'runnable_hold_mig.db'}")


def test_the_migration_adds_both_columns_unset(tmp_path: Path):
    """Binding decisions 5 and 6: an INTEGER NULL baseline and a TEXT reference,
    both meaning "unset" on every existing row.

    A `NOT NULL DEFAULT 0` baseline would claim every one of the 2,196 open
    tickets had been resolved with a zero-cycle estimate.
    """
    engine = _engine(tmp_path)
    with engine.begin() as conn:
        _schema_without_the_new_columns(conn)
        _find_migration().migrate(conn)

        assert NEW_COLUMNS <= set(table_columns(conn, "tickets"))
        row = conn.execute(
            text(
                "SELECT baseline_estimate_cycles, validation_reference_json FROM tickets "
                "WHERE id = 't1'"
            )
        ).one()
        assert row[0] is None
        assert row[1] in ("", None, "{}")


def test_the_migration_leaves_the_estimate_range_alone(tmp_path: Path):
    """Binding decision 6: "the range columns stay, so the original uncertainty
    remains auditable". The migration adds a baseline; it does not move the
    bounds into it.
    """
    engine = _engine(tmp_path)
    with engine.begin() as conn:
        _schema_without_the_new_columns(conn)
        _find_migration().migrate(conn)

        row = conn.execute(
            text("SELECT estimate_low_cycles, estimate_high_cycles FROM tickets WHERE id = 't1'")
        ).one()
        assert tuple(row) == (2, 5)


def test_the_migration_is_idempotent(tmp_path: Path):
    """The suite applies every migration twice, and a hand-set baseline must
    survive the second pass — `add_columns_if_missing`, not a blind ALTER.
    """
    engine = _engine(tmp_path)
    with engine.begin() as conn:
        _schema_without_the_new_columns(conn)
        _find_migration().migrate(conn)
        conn.execute(text("UPDATE tickets SET baseline_estimate_cycles = 4 WHERE id = 't1'"))
        _find_migration().migrate(conn)

        assert (
            conn.execute(
                text("SELECT baseline_estimate_cycles FROM tickets WHERE id = 't1'")
            ).scalar()
            == 4
        )


def test_the_migration_is_a_noop_without_the_tickets_table(tmp_path: Path):
    """Every migration guards its own changes: an empty database applies the
    whole chain, and this one must not be the row that raises.
    """
    engine = _engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS tickets"))
        _find_migration().migrate(conn)


def test_the_migration_is_anchored_after_the_work_model_one(tmp_path: Path):
    """Binding decision 7: "after `20261201_ticket_work_model`. Chain forks are
    legal; never re-point an applied id."

    Pinned because the plan's first revision anchored it after
    `20261201_drop_cycles`, which does not exist.
    """
    item = _find_migration()
    ordered = [entry.id for entry in VERSION_CHAIN.ordered]

    assert WORK_MODEL_ID in ordered
    assert ordered.index(WORK_MODEL_ID) < ordered.index(item.id)


def test_the_model_carries_both_columns():
    """The ORM side of the same two columns, so a session write reaches them."""
    assert NEW_COLUMNS <= set(Ticket.model_fields)
    assert Ticket.model_fields["baseline_estimate_cycles"].default is None
