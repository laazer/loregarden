"""A fork in the migration chain is allowed when its siblings commute.

Two branches written at once both follow the tip they saw. The suite used to
fail on that fork, and the second branch to merge re-pointed its `after` at the
first: on 2026-10-21 one PR did it twice in a few hours (#663, then #667), with
25 migration commits on main since 2026-10-01. That tested the wrong thing.
What a fork risks is narrower: a fresh database applies the siblings in id
order, the live one applied them in merge order, and the two disagree only when
the siblings interact.

So this applies the versioned migrations to a seeded, production-shaped
database twice, with every fork's siblings in id order and then reversed, and
compares every table. Values that differ between two runs in the *same* order
(timestamps a migration stamps) are not the order's doing and are left out.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from loregarden.db import migrations as M
from loregarden.db.migration_registry import SiblingOrder
from loregarden.db.migrations_runner import apply_pending
from sqlalchemy import Connection, bindparam, create_engine, text
from tests.db_templates import copy_database
from tests.prod_shape_templates import ProdShapeTemplate

Migrations = Sequence[tuple[str, Callable[[Connection], None]]]
Row = tuple[object, ...]
#: table -> its schema, its columns, and its rows in a fixed order.
Snapshot = dict[str, tuple[str, tuple[str, ...], list[Row]]]


def _snapshot(database: Path) -> Snapshot:
    engine = create_engine(f"sqlite:///{database}")
    try:
        with engine.connect() as conn:
            tables = conn.execute(
                text(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%' AND name != 'schema_migrations'"
                )
            ).all()
            found: Snapshot = {}
            for name, sql in tables:
                result = conn.execute(text(f'SELECT * FROM "{name}"'))
                columns = tuple(result.keys())
                found[name] = (sql, columns, sorted(map(tuple, result), key=repr))
            return found
    finally:
        engine.dispose()


def _migrated(base: Path, out: Path, migrations: Migrations, forget: Sequence[str]) -> Snapshot:
    """``base`` copied to ``out``, the ``forget`` ids re-run in ``migrations`` order."""
    copy_database(base, out)
    engine = create_engine(f"sqlite:///{out}")
    try:
        if forget:
            with engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM schema_migrations WHERE id IN :ids").bindparams(
                        bindparam("ids", expanding=True)
                    ),
                    {"ids": list(forget)},
                )
        apply_pending(engine, list(migrations))
    finally:
        engine.dispose()
    return _snapshot(out)


def _unstable(one: Snapshot, other: Snapshot) -> set[tuple[str, str]]:
    """(table, column) pairs whose values differ between two identical runs."""
    unstable: set[tuple[str, str]] = set()
    for table, (_, columns, rows) in one.items():
        twins = other.get(table, ("", (), []))[2]
        if rows == twins:
            continue
        for row, twin in zip(rows, twins, strict=False):
            unstable |= {
                (table, column) for column, a, b in zip(columns, row, twin, strict=True) if a != b
            }
    return unstable


def _differs(table: str, one: Snapshot, other: Snapshot, unstable: set[tuple[str, str]]) -> bool:
    """Whether ``table`` differs once its unstable columns are left out.

    Most tables are identical as read, and then so is any subset of their
    columns: only the rest are worth cutting down and sorting again.
    """
    if one.get(table) == other.get(table):
        return False
    return _without(table, one, unstable) != _without(table, other, unstable)


def _without(
    table: str, snapshot: Snapshot, unstable: set[tuple[str, str]]
) -> tuple[str, list[str], list[Row]] | None:
    if table not in snapshot:
        return None
    sql, columns, rows = snapshot[table]
    kept = [at for at, column in enumerate(columns) if (table, column) not in unstable]
    cut = sorted((tuple(row[at] for at in kept) for row in rows), key=repr)
    return sql, [columns[at] for at in kept], cut


def order_dependent_tables(
    base: Path,
    work: Path,
    by_id: Migrations,
    reversed_: Migrations,
    forget: Sequence[str] = (),
) -> list[str]:
    """Tables that end up different when the forks run the other way round.

    ``base`` is copied once, before any run, and all three start from that copy:
    a write to ``base`` between two runs would otherwise show up as the order's
    doing whenever it lands after the twin run and before the reversed one.
    """
    work.mkdir(parents=True, exist_ok=True)
    frozen = work / "frozen_base.db"
    copy_database(base, frozen)
    first = _migrated(frozen, work / "by_id.db", by_id, forget)
    again = _migrated(frozen, work / "by_id_again.db", by_id, forget)
    other = _migrated(frozen, work / "reversed.db", reversed_, forget)
    unstable = _unstable(first, again)
    return sorted(
        table for table in first.keys() | other.keys() if _differs(table, first, other, unstable)
    )


# ---- the real chain --------------------------------------------------------


@pytest.fixture(name="production_shaped")
def production_shaped_fixture(prod_shape_template: ProdShapeTemplate) -> Path:
    """The seeded database (templates, agents, workflows) with production's
    proportions of tickets on top: what data migrations actually rewrite.

    The scenario's template file, with no app booted over it. This used `client`,
    whose app runs the background loops: the merge queue's fast tick fired 15s
    in and rewrote two prod-shape queue entries in this very file, so a run that
    straddled it reported every fork as leaving `merge_queue_entries` different.
    """
    return prod_shape_template.database


def test_migration_forks_commute(production_shaped: Path, tmp_path: Path):
    by_id = M.ordered_migrations(SiblingOrder.BY_ID)
    reversed_ = M.ordered_migrations(SiblingOrder.REVERSED)
    if not M.VERSION_CHAIN.forks:
        assert by_id == reversed_, "no fork, so there is only one order"
    versioned = [item.id for item in M.VERSION_CHAIN.ordered]

    differ = order_dependent_tables(production_shaped, tmp_path, by_id, reversed_, versioned)

    forks = "; ".join(
        f"{', '.join(fork.children)} follow {fork.parent}" for fork in M.VERSION_CHAIN.forks
    )
    assert not differ, (
        f"These migrations do not commute ({forks}): applied the other way round they "
        f"leave {', '.join(differ)} different. One depends on the other, so make it say so: "
        "point its `after` at the one it needs. Do not rename either id."
    )


# ---- the check catches what it claims to -----------------------------------


@pytest.fixture(name="base")
def base_fixture(tmp_path: Path) -> Path:
    database = tmp_path / "base.db"
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE t (k INTEGER PRIMARY KEY, x INTEGER, stamped TEXT)"))
        conn.execute(text("INSERT INTO t (k, x) VALUES (1, 3)"))
    engine.dispose()
    return database


def _sql(statement: str) -> Callable[[Connection], None]:
    def migrate(conn: Connection) -> None:
        conn.execute(text(statement))

    return migrate


def test_siblings_that_interact_are_caught(base: Path, tmp_path: Path):
    set_x = ("20261021_set_x", _sql("UPDATE t SET x = 1"))
    double_x = ("20261021_double_x", _sql("UPDATE t SET x = x * 2"))

    assert order_dependent_tables(base, tmp_path, [set_x, double_x], [double_x, set_x]) == ["t"]


def test_siblings_that_commute_pass(base: Path, tmp_path: Path):
    add_column = ("20261021_add_y", _sql("ALTER TABLE t ADD COLUMN y INTEGER"))
    bump_x = ("20261021_bump_x", _sql("UPDATE t SET x = x + 1"))

    assert order_dependent_tables(base, tmp_path, [add_column, bump_x], [bump_x, add_column]) == []


def test_a_write_to_the_base_between_runs_is_not_an_order_dependence(base: Path, tmp_path: Path):
    """Something else writing the base file (a live app's background tick) after
    the twin run and before the reversed one must not read as non-commuting."""
    calls = 0

    def bump_x(conn: Connection) -> None:
        nonlocal calls
        calls += 1
        conn.execute(text("UPDATE t SET x = x + 1"))
        if calls == 2:  # the twin run: the reversed one copies the base next
            writer = create_engine(f"sqlite:///{base}")
            with writer.begin() as other:
                other.execute(text("UPDATE t SET x = 100"))
            writer.dispose()

    add_column = ("20261021_add_y", _sql("ALTER TABLE t ADD COLUMN y INTEGER"))
    bump = ("20261021_bump_x", bump_x)

    assert order_dependent_tables(base, tmp_path, [add_column, bump], [bump, add_column]) == []
    assert calls == 3


def test_a_timestamp_alone_is_not_an_order_dependence(base: Path, tmp_path: Path):
    """Two runs in one order differ in a stamp too; that is not the order's doing.
    Random rather than a clock, so the two runs cannot land on the same tick."""
    stamp = ("20261021_stamp", _sql("UPDATE t SET stamped = hex(randomblob(8))"))
    bump_x = ("20261021_bump_x", _sql("UPDATE t SET x = x + 1"))

    assert order_dependent_tables(base, tmp_path, [stamp, bump_x], [bump_x, stamp]) == []
