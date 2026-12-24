"""Drop the dead Cycle sprint model and tickets.cycle_id (lg-cycles-one-2848).

Tests cover AC1-AC10:
- AC1: append-only versioned migration `20261201_drop_cycles` registered cleanly
- AC2-AC3: old-shape rebuild removes `tickets.cycle_id`, its FK, `ix_tickets_cycle_id`,
  `cycles`, and `ix_cycles_workspace_id`, while preserving all other columns, rows,
  indexes (including partial unique `ux_tickets_workspace_ticket_number`), FKs, and
  enforced CHECK `ck_tickets_workspace_binding`, with clean `PRAGMA foreign_key_check`
- AC4-AC5: pre-check refuses before any change when unexpected `cycles` rows,
  unexpected/orphan/empty-string `tickets.cycle_id` values, or >13 non-null refs exist
- AC6: happy path accepts 0..13 refs to the bootstrap row (`<= 13`, not `== 13`)
- AC7: idempotent rerun, absent/absent, column-present/table-absent (fresh DB path),
  column-absent/table-present, and missing `tickets` table
- AC8: `migration_utils.rebuild_without_column` skips dropped column's FK and any
  single or composite index referencing it, and preserves `relax_not_null` callers
- AC9: `'cycles'` in `RETIRED_TABLES` dropped when empty, kept+warned when non-empty,
  and dropped at server boot
- AC10: `Cycle`, `CycleStatus`, `Ticket.cycle_id` removed from models and fresh DBs
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest
from loregarden.db.migration_utils import (
    index_exists,
    rebuild_without_column,
    relax_not_null,
    table_columns,
    table_exists,
    table_sql,
)
from loregarden.db.migrations import MIGRATIONS, apply_migrations
from loregarden.db.migrations_runner import apply_pending
from loregarden.db.migrations_ticket_ids import TICKET_NUMBER_INDEX, m_unique_ticket_number
from loregarden.db.migrations_ticket_workspace import CHECK_NAME
from loregarden.db.retired_tables import RETIRED_TABLES, drop_retired_tables
from loregarden.db.versions.drop_cycles import m_drop_cycles
from loregarden.models import domain
from loregarden.models.domain import Ticket, WorkItemType, enums, tables
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel
from tests.factories import make_ticket, make_workspace

BOOTSTRAP_CYCLE_ID = "cc827afa-d0e7-4e03-9705-a1a5f4017297"
MIGRATION_ID = "20261201_drop_cycles"

CYCLES_DDL = (
    "CREATE TABLE IF NOT EXISTS cycles ("
    "id VARCHAR PRIMARY KEY, "
    "workspace_id VARCHAR NOT NULL REFERENCES workspaces (id), "
    "name VARCHAR NOT NULL, "
    "status VARCHAR(9) NOT NULL DEFAULT 'planned', "
    "goal VARCHAR NOT NULL DEFAULT '', "
    "created_at DATETIME NOT NULL)"
)
CYCLES_INDEX_DDL = "CREATE INDEX IF NOT EXISTS ix_cycles_workspace_id ON cycles (workspace_id)"


def _install_old_cycles_shape(engine) -> None:
    """Ensure `engine` has the pre-migration `cycles` table, FK, and indexes."""
    with engine.begin() as conn:
        conn.execute(text(CYCLES_DDL))
        conn.execute(text(CYCLES_INDEX_DDL))
        if "cycle_id" not in table_columns(conn, "tickets"):
            conn.execute(
                text("ALTER TABLE tickets ADD COLUMN cycle_id VARCHAR REFERENCES cycles (id)")
            )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tickets_cycle_id ON tickets (cycle_id)"))
        if not index_exists(conn, TICKET_NUMBER_INDEX):
            m_unique_ticket_number(conn)


def _insert_cycle(
    conn,
    *,
    cycle_id: str,
    workspace_id: str = "ws",
    name: str = "Bootstrap Sprint",
    status: str = "completed",
) -> None:
    conn.execute(
        text(
            "INSERT INTO cycles (id, workspace_id, name, status, goal, created_at) "
            "VALUES (:id, :ws, :name, :status, '', :ts)"
        ),
        {
            "id": cycle_id,
            "ws": workspace_id,
            "name": name,
            "status": status,
            "ts": datetime(2026, 7, 1, tzinfo=timezone.utc).replace(tzinfo=None).isoformat(),
        },
    )


def _ticket_indexes(conn) -> dict[str, str]:
    rows = conn.execute(
        text(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = 'tickets' AND sql IS NOT NULL"
        )
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def _ticket_fks(conn) -> set[tuple[str, str, str]]:
    rows = conn.execute(text("PRAGMA foreign_key_list(tickets)")).fetchall()
    return {(row[2], row[3], row[4]) for row in rows}


def _ticket_snapshot_without_cycle_id(conn) -> list[tuple]:
    cols = sorted(table_columns(conn, "tickets") - {"cycle_id"})
    col_list = ", ".join(f'"{c}"' for c in cols)
    return conn.execute(text(f"SELECT {col_list} FROM tickets ORDER BY id")).fetchall()


def _run_drop_cycles(engine) -> list[str]:
    """Run `m_drop_cycles` through the real runner envelope (FK=OFF, single tx, FK=ON)."""
    return apply_pending(engine, [(MIGRATION_ID, m_drop_cycles)])


def _seed_old_schema(engine, *, bootstrap_refs: int = 13) -> None:
    """Populate `engine` with old-shape schema, workspace, bootstrap cycle, and tickets."""
    _install_old_cycles_shape(engine)
    with Session(engine) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
        parent = make_ticket(
            session,
            workspace_id="ws",
            ticket_id="t-parent",
            external_id="ws-0",
            title="Parent ticket",
        )
        # Child ticket exercises self-referential parent_ticket_id FK during rebuild.
        make_ticket(
            session,
            workspace_id="ws",
            ticket_id="t-child",
            external_id="ws-child",
            title="Child ticket",
            parent_ticket_id=parent.id,
        )
        # Initiative exercises the NULL-workspace side of ck_tickets_workspace_binding.
        make_ticket(
            session,
            workspace_id=None,
            ticket_id="t-init",
            external_id="init-1",
            title="Initiative",
            work_item_type=WorkItemType.INITIATIVE,
        )
        for i in range(1, bootstrap_refs + 1):
            make_ticket(
                session,
                workspace_id="ws",
                ticket_id=f"t-boot-{i}",
                external_id=f"ws-boot-{i}",
                title=f"Bootstrap ticket {i}",
            )

    with engine.begin() as conn:
        _insert_cycle(conn, cycle_id=BOOTSTRAP_CYCLE_ID)
        for i in range(1, bootstrap_refs + 1):
            conn.execute(
                text("UPDATE tickets SET cycle_id = :cid, ticket_number = :num WHERE id = :tid"),
                {"cid": BOOTSTRAP_CYCLE_ID, "num": i, "tid": f"t-boot-{i}"},
            )


# ---------------------------------------------------------------------------
# AC1: Migration registration
# ---------------------------------------------------------------------------


def test_migration_is_registered_in_migrations_list() -> None:
    ids = [mid for mid, _ in MIGRATIONS]
    assert MIGRATION_ID in ids


# ---------------------------------------------------------------------------
# AC2 & AC3: Happy path on old-shape DB with 13 bootstrap refs (upper boundary)
# ---------------------------------------------------------------------------


def test_happy_path_drops_cycle_id_and_cycles_and_preserves_schema_and_data(isolated_db) -> None:
    _seed_old_schema(isolated_db, bootstrap_refs=13)

    with isolated_db.connect() as conn:
        cols_before = table_columns(conn, "tickets")
        indexes_before = _ticket_indexes(conn)
        fks_before = _ticket_fks(conn)
        rows_before = _ticket_snapshot_without_cycle_id(conn)
        assert "cycle_id" in cols_before
        assert "ix_tickets_cycle_id" in indexes_before
        assert TICKET_NUMBER_INDEX in indexes_before
        assert ("cycles", "cycle_id", "id") in fks_before
        assert table_exists(conn, "cycles")
        assert index_exists(conn, "ix_cycles_workspace_id")

    applied = _run_drop_cycles(isolated_db)
    assert applied == [MIGRATION_ID]

    with isolated_db.connect() as conn:
        # AC2: column, table, and both indexes are gone.
        assert table_columns(conn, "tickets") == cols_before - {"cycle_id"}
        assert not table_exists(conn, "cycles")
        assert not index_exists(conn, "ix_tickets_cycle_id")
        assert not index_exists(conn, "ix_cycles_workspace_id")

        # AC3: every other index (including partial unique SQL), FK, and row is preserved.
        indexes_after = _ticket_indexes(conn)
        expected_indexes = {k: v for k, v in indexes_before.items() if k != "ix_tickets_cycle_id"}
        assert indexes_after == expected_indexes
        assert "WHERE ticket_number > 0" in indexes_after[TICKET_NUMBER_INDEX]

        assert _ticket_fks(conn) == fks_before - {("cycles", "cycle_id", "id")}
        assert ("workspaces", "workspace_id", "id") in _ticket_fks(conn)
        assert ("tickets", "parent_ticket_id", "id") in _ticket_fks(conn)
        assert _ticket_snapshot_without_cycle_id(conn) == rows_before

        # AC3: CHECK ck_tickets_workspace_binding is present in DDL and PRAGMA FK check is clean.
        ddl = table_sql(conn, "tickets") or ""
        assert CHECK_NAME in ddl
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []

    # AC3: CHECK constraint is actively enforced in both directions after rebuild.
    with pytest.raises(IntegrityError):
        with Session(isolated_db) as session:
            session.add(
                Ticket(
                    id="bad-task",
                    external_id="bad-task",
                    workspace_id=None,
                    title="Task without workspace",
                    work_item_type=WorkItemType.TASK,
                )
            )
            session.commit()

    with pytest.raises(IntegrityError):
        with isolated_db.begin() as conn:
            conn.execute(text("UPDATE tickets SET workspace_id = 'ws' WHERE id = 't-init'"))

    # AC3: Partial unique index ux_tickets_workspace_ticket_number is still enforced.
    with pytest.raises(IntegrityError):
        with isolated_db.begin() as conn:
            conn.execute(text("UPDATE tickets SET ticket_number = 1 WHERE id = 't-boot-2'"))


# ---------------------------------------------------------------------------
# AC4: Pre-check refuses extra rows in cycles BEFORE any change
# ---------------------------------------------------------------------------


def test_refuses_when_cycles_has_extra_rows_before_any_change(isolated_db) -> None:
    """Extra rows beside bootstrap row -> RuntimeError naming count (2), zero DDL executed."""
    _seed_old_schema(isolated_db, bootstrap_refs=3)
    with isolated_db.begin() as conn:
        _insert_cycle(conn, cycle_id="extra-1", name="Sprint 2")
        _insert_cycle(conn, cycle_id="extra-2", name="Sprint 3")
        rows_before = _ticket_snapshot_without_cycle_id(conn)

    # Call directly on a live transaction without rolling back yet so a wrong
    # implementation that mutates schema before the pre-check cannot hide behind rollback.
    with isolated_db.begin() as conn:
        with pytest.raises(RuntimeError) as exc_info:
            m_drop_cycles(conn)
        assert "2" in str(exc_info.value)
        assert table_exists(conn, "cycles")
        assert "cycle_id" in table_columns(conn, "tickets")
        assert index_exists(conn, "ix_tickets_cycle_id")
        assert conn.execute(text("SELECT COUNT(*) FROM cycles")).scalar_one() == 3
        assert _ticket_snapshot_without_cycle_id(conn) == rows_before


def test_refuses_when_cycles_has_only_a_non_bootstrap_row(isolated_db) -> None:
    """Mutation killer: 1 total row that is NOT the bootstrap id must still refuse (count=1)."""
    _install_old_cycles_shape(isolated_db)
    with Session(isolated_db) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
    with isolated_db.begin() as conn:
        _insert_cycle(conn, cycle_id="not-the-bootstrap-id", name="Other Sprint")

    with isolated_db.begin() as conn:
        with pytest.raises(RuntimeError) as exc_info:
            m_drop_cycles(conn)
        assert "1" in str(exc_info.value)
        assert table_exists(conn, "cycles")
        assert "cycle_id" in table_columns(conn, "tickets")


# ---------------------------------------------------------------------------
# AC5: Pre-check refuses unexpected/orphan/empty cycle_id and >13 refs
# ---------------------------------------------------------------------------


def test_refuses_when_tickets_have_orphan_non_bootstrap_cycle_id(isolated_db) -> None:
    """Orphan non-bootstrap cycle_ids (no matching cycles row) -> RuntimeError naming count (2)."""
    _seed_old_schema(isolated_db, bootstrap_refs=2)
    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            conn.execute(
                text("UPDATE tickets SET cycle_id = 'orphan-cycle-a' WHERE id = 't-parent'")
            )
            conn.execute(
                text("UPDATE tickets SET cycle_id = 'orphan-cycle-b' WHERE id = 't-child'")
            )
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    with isolated_db.begin() as conn:
        with pytest.raises(RuntimeError) as exc_info:
            m_drop_cycles(conn)
        assert "2" in str(exc_info.value)
        assert table_exists(conn, "cycles")
        assert "cycle_id" in table_columns(conn, "tickets")
        orphan_count = conn.execute(
            text("SELECT COUNT(*) FROM tickets WHERE cycle_id IS NOT NULL AND cycle_id != :cid"),
            {"cid": BOOTSTRAP_CYCLE_ID},
        ).scalar_one()
        assert orphan_count == 2


def test_refuses_when_ticket_has_empty_string_cycle_id(isolated_db) -> None:
    """Mutation killer: empty string '' is non-null and not the bootstrap id -> must refuse."""
    _seed_old_schema(isolated_db, bootstrap_refs=1)
    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            conn.execute(text("UPDATE tickets SET cycle_id = '' WHERE id = 't-parent'"))
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    with isolated_db.begin() as conn:
        with pytest.raises(RuntimeError) as exc_info:
            m_drop_cycles(conn)
        assert "1" in str(exc_info.value)
        assert table_exists(conn, "cycles")
        assert "cycle_id" in table_columns(conn, "tickets")


def test_refuses_unexpected_cycle_id_even_when_cycles_table_is_absent(isolated_db) -> None:
    """Mutation killer: pre-check on tickets.cycle_id must still run if cycles table is absent."""
    with Session(isolated_db) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
        make_ticket(session, workspace_id="ws", ticket_id="t-1", external_id="ws-1")

    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            conn.execute(text("DROP TABLE IF EXISTS cycles"))
            if "cycle_id" not in table_columns(conn, "tickets"):
                conn.execute(text("ALTER TABLE tickets ADD COLUMN cycle_id TEXT"))
            conn.execute(text("UPDATE tickets SET cycle_id = 'stray-id' WHERE id = 't-1'"))
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    with isolated_db.begin() as conn:
        with pytest.raises(RuntimeError) as exc_info:
            m_drop_cycles(conn)
        assert "1" in str(exc_info.value)
        assert "cycle_id" in table_columns(conn, "tickets")


def test_refuses_when_total_non_null_bootstrap_refs_exceed_13(isolated_db) -> None:
    """Exact boundary 14 (> 13) bootstrap refs -> RuntimeError naming 14, nothing dropped."""
    _seed_old_schema(isolated_db, bootstrap_refs=14)

    with isolated_db.begin() as conn:
        with pytest.raises(RuntimeError) as exc_info:
            m_drop_cycles(conn)
        assert "14" in str(exc_info.value)
        assert table_exists(conn, "cycles")
        assert "cycle_id" in table_columns(conn, "tickets")
        count = conn.execute(
            text("SELECT COUNT(*) FROM tickets WHERE cycle_id IS NOT NULL")
        ).scalar_one()
        assert count == 14


# ---------------------------------------------------------------------------
# AC6: Accepts 0..13 refs (<= 13, not == 13)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ref_count", [0, 5])
def test_accepts_zero_and_partial_bootstrap_ref_counts(isolated_db, ref_count: int) -> None:
    _seed_old_schema(isolated_db, bootstrap_refs=ref_count)

    _run_drop_cycles(isolated_db)

    with isolated_db.connect() as conn:
        assert "cycle_id" not in table_columns(conn, "tickets")
        assert not table_exists(conn, "cycles")
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []


# ---------------------------------------------------------------------------
# AC7: Idempotent and guarded across all absent/present combinations
# ---------------------------------------------------------------------------


def test_idempotent_when_run_twice(isolated_db) -> None:
    _seed_old_schema(isolated_db, bootstrap_refs=2)
    _run_drop_cycles(isolated_db)

    with isolated_db.connect() as conn:
        cols_after_first = table_columns(conn, "tickets")
        indexes_after_first = _ticket_indexes(conn)
        rows_after_first = _ticket_snapshot_without_cycle_id(conn)

    # Re-invoke the migration function directly (as the suite's replay tests do).
    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            m_drop_cycles(conn)
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    with isolated_db.connect() as conn:
        assert table_columns(conn, "tickets") == cols_after_first
        assert _ticket_indexes(conn) == indexes_after_first
        assert _ticket_snapshot_without_cycle_id(conn) == rows_after_first
        assert not table_exists(conn, "cycles")


def test_column_absent_and_table_absent_is_a_no_op(isolated_db) -> None:
    with Session(isolated_db) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
        make_ticket(session, workspace_id="ws", ticket_id="t-1", external_id="ws-1")

    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            if "cycle_id" in table_columns(conn, "tickets"):
                rebuild_without_column(
                    conn,
                    "tickets",
                    "cycle_id",
                    extra_constraints=[
                        f'CONSTRAINT "{CHECK_NAME}" '
                        "CHECK ((workspace_id IS NULL) = (work_item_type = 'initiative'))"
                    ],
                )
            conn.execute(text("DROP TABLE IF EXISTS cycles"))
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    _run_drop_cycles(isolated_db)

    with isolated_db.connect() as conn:
        assert "cycle_id" not in table_columns(conn, "tickets")
        assert not table_exists(conn, "cycles")
        assert CHECK_NAME in (table_sql(conn, "tickets") or "")
        assert conn.execute(text("SELECT COUNT(*) FROM tickets")).scalar_one() == 1


def test_column_present_bare_and_table_absent_fresh_db_path(isolated_db) -> None:
    """Fresh DB shape: create_all omits cycles/cycle_id, frozen m_ticket_columns adds bare cycle_id."""
    with Session(isolated_db) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
        make_ticket(session, workspace_id="ws", ticket_id="t-1", external_id="ws-1")

    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            if "cycle_id" in table_columns(conn, "tickets"):
                rebuild_without_column(
                    conn,
                    "tickets",
                    "cycle_id",
                    extra_constraints=[
                        f'CONSTRAINT "{CHECK_NAME}" '
                        "CHECK ((workspace_id IS NULL) = (work_item_type = 'initiative'))"
                    ],
                )
            conn.execute(text("DROP TABLE IF EXISTS cycles"))
            # Simulate frozen db/migrations_frozen_tickets.py m_ticket_columns adding bare cycle_id TEXT (no FK, no index).
            conn.execute(text("ALTER TABLE tickets ADD COLUMN cycle_id TEXT"))
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    _run_drop_cycles(isolated_db)

    with isolated_db.connect() as conn:
        assert "cycle_id" not in table_columns(conn, "tickets")
        assert not table_exists(conn, "cycles")
        assert CHECK_NAME in (table_sql(conn, "tickets") or "")
        assert conn.execute(text("SELECT COUNT(*) FROM tickets")).scalar_one() == 1


def test_column_absent_and_cycles_table_present_still_drops_cycles(isolated_db) -> None:
    """Mutation killer: early return on missing cycle_id would leave cycles table behind."""
    with Session(isolated_db) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            if "cycle_id" in table_columns(conn, "tickets"):
                rebuild_without_column(
                    conn,
                    "tickets",
                    "cycle_id",
                    extra_constraints=[
                        f'CONSTRAINT "{CHECK_NAME}" '
                        "CHECK ((workspace_id IS NULL) = (work_item_type = 'initiative'))"
                    ],
                )
            conn.execute(text(CYCLES_DDL))
            _insert_cycle(conn, cycle_id=BOOTSTRAP_CYCLE_ID)
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    _run_drop_cycles(isolated_db)

    with isolated_db.connect() as conn:
        assert not table_exists(conn, "cycles")
        assert "cycle_id" not in table_columns(conn, "tickets")


def test_column_absent_and_cycles_table_has_extra_row_still_refuses(isolated_db) -> None:
    """Mutation killer: pre-check on cycles must run even when tickets.cycle_id is already gone."""
    with Session(isolated_db) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
    with isolated_db.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.rollback()
        with conn.begin():
            if "cycle_id" in table_columns(conn, "tickets"):
                rebuild_without_column(conn, "tickets", "cycle_id")
            conn.execute(text(CYCLES_DDL))
            _insert_cycle(conn, cycle_id="unexpected-cycle")
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.rollback()

    with isolated_db.begin() as conn:
        with pytest.raises(RuntimeError) as exc_info:
            m_drop_cycles(conn)
        assert "1" in str(exc_info.value)
        assert table_exists(conn, "cycles")


def test_missing_tickets_table_is_a_no_op() -> None:
    """An empty DB with neither tickets nor cycles must not fail."""
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        m_drop_cycles(conn)
        assert not table_exists(conn, "tickets")
        assert not table_exists(conn, "cycles")


# ---------------------------------------------------------------------------
# AC8: migration_utils.rebuild_without_column helper + relax_not_null intact
# ---------------------------------------------------------------------------


def test_rebuild_without_column_skips_dropped_fk_and_single_and_composite_indexes() -> None:
    """Composite index (keep_col, obsolete_id) kills a check that only inspects index_info[0]."""
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE parents (id TEXT PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE obsolete (id TEXT PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE items ("
                "id TEXT PRIMARY KEY, "
                "parent_id TEXT NOT NULL REFERENCES parents (id), "
                "obsolete_id TEXT REFERENCES obsolete (id), "
                "code INTEGER NOT NULL DEFAULT 0)"
            )
        )
        conn.execute(text("CREATE INDEX ix_items_obsolete ON items (obsolete_id)"))
        conn.execute(text("CREATE INDEX ix_items_composite ON items (parent_id, obsolete_id)"))
        conn.execute(text("CREATE INDEX ix_items_parent ON items (parent_id)"))
        conn.execute(
            text(
                "CREATE UNIQUE INDEX ux_items_parent_code ON items (parent_id, code) WHERE code > 0"
            )
        )
        conn.execute(text("INSERT INTO parents VALUES ('p1')"))
        conn.execute(text("INSERT INTO obsolete VALUES ('o1')"))
        conn.execute(text("INSERT INTO items VALUES ('i1', 'p1', 'o1', 7)"))

        rebuild_without_column(
            conn,
            "items",
            "obsolete_id",
            extra_constraints=['CONSTRAINT "ck_items_code_nonneg" CHECK (code >= 0)'],
        )

        assert table_columns(conn, "items") == {"id", "parent_id", "code"}
        fks = {(fk[2], fk[3], fk[4]) for fk in conn.execute(text("PRAGMA foreign_key_list(items)"))}
        assert fks == {("parents", "parent_id", "id")}
        indexes = {
            row[0]: row[1]
            for row in conn.execute(
                text(
                    "SELECT name, sql FROM sqlite_master "
                    "WHERE type='index' AND tbl_name='items' AND sql IS NOT NULL"
                )
            )
        }
        assert set(indexes) == {"ix_items_parent", "ux_items_parent_code"}
        assert "WHERE code > 0" in indexes["ux_items_parent_code"]
        assert conn.execute(text("SELECT id, parent_id, code FROM items")).fetchall() == [
            ("i1", "p1", 7)
        ]
        assert "ck_items_code_nonneg" in (table_sql(conn, "items") or "")

        with pytest.raises(IntegrityError):
            conn.execute(text("INSERT INTO items VALUES ('i2', 'p1', -1)"))


def test_rebuild_without_column_is_guarded_when_table_or_column_missing() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        # Missing table -> no-op.
        rebuild_without_column(conn, "nonexistent", "col")

        # Present table, missing column -> no-op (existing CHECK must not be stripped by a rebuild).
        conn.execute(
            text(
                "CREATE TABLE kept (id TEXT PRIMARY KEY, val INTEGER, "
                'CONSTRAINT "ck_val_pos" CHECK (val > 0))'
            )
        )
        before_sql = table_sql(conn, "kept")
        rebuild_without_column(conn, "kept", "missing_col")
        assert table_sql(conn, "kept") == before_sql


def test_relax_not_null_still_preserves_fks_and_indexes() -> None:
    """AC8: existing _rebuild_table/relax_not_null behavior is unchanged."""
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE parents (id TEXT PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE children ("
                "id TEXT PRIMARY KEY, "
                "parent_id TEXT NOT NULL REFERENCES parents (id))"
            )
        )
        conn.execute(text("CREATE INDEX ix_children_parent ON children (parent_id)"))
        conn.execute(text("INSERT INTO parents VALUES ('p1')"))
        conn.execute(text("INSERT INTO children VALUES ('c1', 'p1')"))

        relax_not_null(conn, "children", "parent_id")

        conn.execute(text("INSERT INTO children VALUES ('c2', NULL)"))
        assert index_exists(conn, "ix_children_parent")
        fks = {
            (fk[2], fk[3], fk[4]) for fk in conn.execute(text("PRAGMA foreign_key_list(children)"))
        }
        assert fks == {("parents", "parent_id", "id")}


# ---------------------------------------------------------------------------
# AC9: Retired table handling for 'cycles'
# ---------------------------------------------------------------------------


def test_cycles_is_in_retired_tables() -> None:
    assert "cycles" in RETIRED_TABLES


def test_drop_retired_tables_drops_empty_recreated_cycles(isolated_db) -> None:
    with isolated_db.begin() as conn:
        conn.execute(text(CYCLES_DDL))
        conn.execute(text("DELETE FROM cycles"))

    assert "cycles" in drop_retired_tables(isolated_db)
    with isolated_db.connect() as conn:
        assert not table_exists(conn, "cycles")
    assert drop_retired_tables(isolated_db) == []


def test_drop_retired_tables_keeps_and_warns_about_non_empty_cycles(isolated_db, caplog) -> None:
    with Session(isolated_db) as session:
        make_workspace(session, workspace_id="ws", slug="ws")
    with isolated_db.begin() as conn:
        conn.execute(text(CYCLES_DDL))
        _insert_cycle(conn, cycle_id=BOOTSTRAP_CYCLE_ID)

    with caplog.at_level(logging.WARNING):
        dropped = drop_retired_tables(isolated_db)

    assert "cycles" not in dropped
    with isolated_db.connect() as conn:
        assert table_exists(conn, "cycles")
    assert "cycles" in caplog.text


def test_server_drops_empty_recreated_cycles_at_boot(booted_client, isolated_db) -> None:
    with isolated_db.begin() as conn:
        conn.execute(text(CYCLES_DDL))
        conn.execute(text("DELETE FROM cycles"))

    with booted_client:
        pass

    with isolated_db.connect() as conn:
        assert not table_exists(conn, "cycles")


# ---------------------------------------------------------------------------
# AC10: Models removed and fresh DB create_all + apply_migrations has no cycles/cycle_id
# ---------------------------------------------------------------------------


def test_cycle_models_and_ticket_cycle_id_are_removed() -> None:
    assert not hasattr(tables, "Cycle")
    assert not hasattr(enums, "CycleStatus")
    assert not hasattr(domain, "Cycle")
    assert not hasattr(domain, "CycleStatus")
    assert "cycle_id" not in Ticket.model_fields


def test_fresh_db_create_all_and_apply_migrations_end_without_cycles_or_cycle_id(
    tmp_path,
) -> None:
    """End-to-end fresh DB: create_all has neither; apply_migrations runs frozen m_ticket_columns
    then 20261201_drop_cycles and ends with neither and with CHECK preserved."""
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    SQLModel.metadata.create_all(engine)

    with engine.connect() as conn:
        assert not table_exists(conn, "cycles")
        assert "cycle_id" not in table_columns(conn, "tickets")

    applied = apply_migrations(engine)
    assert MIGRATION_ID in applied

    with engine.connect() as conn:
        assert not table_exists(conn, "cycles")
        assert "cycle_id" not in table_columns(conn, "tickets")
        assert CHECK_NAME in (table_sql(conn, "tickets") or "")
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
