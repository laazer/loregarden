"""Migration tests for work-model columns, backfill, logging, and re-run safety (AC1–AC4).

Locates the versioned migration dynamically through `VERSION_CHAIN` so the tests
pin the contract without coupling to a particular filename or migration id.
"""

from __future__ import annotations

import inspect
import logging
from pathlib import Path

from loregarden.db.migration_utils import table_columns
from loregarden.db.migrations import VERSION_CHAIN
from sqlalchemy import Connection, text
from sqlmodel import create_engine

NEW_COLUMNS = frozenset(
    {
        "kind",
        "is_conceptual",
        "is_integration_point",
        "is_theme",
        "estimate_low_cycles",
        "estimate_high_cycles",
        "risk_cause",
        "risk_effect",
        "risk_impact",
    }
)


def _find_work_model_migration():
    """Find the versioned migration that adds the work-model columns to `tickets`."""
    for item in VERSION_CHAIN.ordered:
        module = inspect.getmodule(item.migrate)
        source = (
            inspect.getsource(module) if module is not None else inspect.getsource(item.migrate)
        )
        if "is_integration_point" in source and "estimate_low_cycles" in source:
            return item.migrate
    raise AssertionError(
        "No versioned migration in server/loregarden/db/versions/ adds the work-model "
        "columns (is_integration_point, estimate_low_cycles, ...) to tickets"
    )


def _legacy_schema(conn: Connection) -> None:
    """`workspaces` and `tickets` tables as they stood before the work-model migration."""
    conn.execute(text("DROP TABLE IF EXISTS tickets"))
    conn.execute(text("DROP TABLE IF EXISTS workspaces"))
    conn.execute(
        text(
            """
            CREATE TABLE workspaces (
                id VARCHAR PRIMARY KEY,
                slug VARCHAR NOT NULL UNIQUE,
                name VARCHAR NOT NULL
            )
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE TABLE tickets (
                id VARCHAR PRIMARY KEY,
                external_id VARCHAR NOT NULL DEFAULT '',
                workspace_id VARCHAR,
                title VARCHAR NOT NULL,
                state VARCHAR NOT NULL DEFAULT 'backlog',
                work_item_type VARCHAR NOT NULL DEFAULT 'task',
                parent_ticket_id VARCHAR
            )
            """
        )
    )
    conn.execute(
        text(
            "INSERT INTO workspaces (id, slug, name) VALUES "
            "('ws-a', 'alpha', 'Alpha'), ('ws-b', 'beta', 'Beta')"
        )
    )


def _insert_ticket(
    conn: Connection,
    ticket_id: str,
    *,
    work_item_type: str,
    workspace_id: str | None = "ws-a",
    parent_ticket_id: str | None = None,
) -> None:
    conn.execute(
        text(
            "INSERT INTO tickets (id, external_id, workspace_id, title, work_item_type, parent_ticket_id) "
            "VALUES (:id, :ext, :ws, :title, :wtype, :parent)"
        ),
        {
            "id": ticket_id,
            "ext": f"t-{ticket_id}",
            "ws": workspace_id,
            "title": f"Ticket {ticket_id}",
            "wtype": work_item_type,
            "parent": parent_ticket_id,
        },
    )


def _fresh_engine(tmp_path: Path):
    return create_engine(f"sqlite:///{tmp_path / 'work_model_mig.db'}")


def test_migration_adds_all_nine_columns_with_expected_defaults(tmp_path: Path):
    """AC1: adds all nine columns when absent, with exact default values."""
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        _insert_ticket(conn, "t1", work_item_type="feature")
        assert not (table_columns(conn, "tickets") & NEW_COLUMNS)

        migrate(conn)

        assert NEW_COLUMNS <= table_columns(conn, "tickets")
        row = conn.execute(
            text(
                "SELECT kind, is_conceptual, is_integration_point, is_theme, "
                "estimate_low_cycles, estimate_high_cycles, risk_cause, risk_effect, risk_impact "
                "FROM tickets WHERE id = 't1'"
            )
        ).one()

    assert tuple(row) == ("build", 0, 0, 0, None, None, "", "", "")


def test_migration_adds_only_missing_columns_when_some_exist(tmp_path: Path):
    """AC1: each column is added only when absent (partial pre-existing schema succeeds)."""
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        conn.execute(text("ALTER TABLE tickets ADD COLUMN estimate_low_cycles INTEGER"))
        conn.execute(text("ALTER TABLE tickets ADD COLUMN risk_cause TEXT NOT NULL DEFAULT ''"))
        _insert_ticket(conn, "t1", work_item_type="bug")

        migrate(conn)

        assert NEW_COLUMNS <= table_columns(conn, "tickets")
        kind = conn.execute(text("SELECT kind FROM tickets WHERE id = 't1'")).scalar_one()
    assert kind == "fix"


def test_migration_is_idempotent_when_applied_twice(tmp_path: Path):
    """AC1: applying the migration twice raises nothing and changes no row."""
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        _insert_ticket(conn, "ms", work_item_type="milestone")
        _insert_ticket(conn, "bug1", work_item_type="bug", parent_ticket_id="ms")

        migrate(conn)
        after_first = conn.execute(
            text(
                "SELECT id, kind, is_conceptual, is_integration_point, is_theme, "
                "estimate_low_cycles, estimate_high_cycles, risk_cause, risk_effect, risk_impact "
                "FROM tickets ORDER BY id"
            )
        ).fetchall()

        migrate(conn)
        after_second = conn.execute(
            text(
                "SELECT id, kind, is_conceptual, is_integration_point, is_theme, "
                "estimate_low_cycles, estimate_high_cycles, risk_cause, risk_effect, risk_impact "
                "FROM tickets ORDER BY id"
            )
        ).fetchall()

    assert after_first == after_second


def test_migration_noop_when_tickets_table_absent(tmp_path: Path):
    """Break pass (AC1): partial schema without `tickets` table must not raise."""
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        migrate(conn)


def test_kind_backfill_maps_bug_to_fix_and_all_other_types_to_build(tmp_path: Path):
    """AC2: bug -> fix; feature, milestone, capability, task, initiative -> build."""
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        _insert_ticket(conn, "t_init", work_item_type="initiative", workspace_id=None)
        _insert_ticket(conn, "t_ms", work_item_type="milestone", parent_ticket_id="t_init")
        _insert_ticket(conn, "t_feat", work_item_type="feature", parent_ticket_id="t_ms")
        _insert_ticket(conn, "t_cap", work_item_type="capability", parent_ticket_id="t_feat")
        _insert_ticket(conn, "t_task", work_item_type="task", parent_ticket_id="t_cap")
        _insert_ticket(conn, "t_bug", work_item_type="bug", parent_ticket_id="t_cap")

        migrate(conn)

        rows = dict(conn.execute(text("SELECT id, kind FROM tickets")).fetchall())

    assert rows == {
        "t_init": "build",
        "t_ms": "build",
        "t_feat": "build",
        "t_cap": "build",
        "t_task": "build",
        "t_bug": "fix",
    }


def test_flag_backfill_sets_integration_point_on_landing_tree_roots_only(tmp_path: Path):
    """AC3: is_conceptual/is_theme false everywhere; is_integration_point true only on
    non-initiative tickets with >=1 child whose parent is NULL, an initiative, or dangling.
    """
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        # 1. Root with children (and deep descendants beneath a non-root child that has children)
        _insert_ticket(conn, "ms_root_with_child", work_item_type="milestone")
        _insert_ticket(
            conn, "feat_under_ms", work_item_type="feature", parent_ticket_id="ms_root_with_child"
        )
        _insert_ticket(
            conn, "cap_deep", work_item_type="capability", parent_ticket_id="feat_under_ms"
        )
        _insert_ticket(conn, "task_deep", work_item_type="task", parent_ticket_id="cap_deep")

        # 2. Childless root
        _insert_ticket(conn, "ms_childless", work_item_type="milestone")

        # 3. Feature root with children (non-milestone landing-tree root)
        _insert_ticket(conn, "feat_root_with_child", work_item_type="feature")
        _insert_ticket(
            conn,
            "bug_under_feat_root",
            work_item_type="bug",
            parent_ticket_id="feat_root_with_child",
        )

        # 4. Initiative with children: initiative itself is false, its child with children is true,
        #    its childless child is false
        _insert_ticket(conn, "init_1", work_item_type="initiative", workspace_id=None)
        _insert_ticket(
            conn, "ms_under_init_with_child", work_item_type="milestone", parent_ticket_id="init_1"
        )
        _insert_ticket(
            conn,
            "feat_under_init_ms",
            work_item_type="feature",
            parent_ticket_id="ms_under_init_with_child",
        )
        _insert_ticket(
            conn, "ms_under_init_childless", work_item_type="milestone", parent_ticket_id="init_1"
        )

        # 5. Dangling parent with children -> true; dangling parent without children -> false
        _insert_ticket(
            conn, "dangling_with_child", work_item_type="feature", parent_ticket_id="ghost-parent"
        )
        _insert_ticket(
            conn,
            "task_under_dangling",
            work_item_type="task",
            parent_ticket_id="dangling_with_child",
        )
        _insert_ticket(
            conn, "dangling_childless", work_item_type="feature", parent_ticket_id="ghost-parent-2"
        )

        migrate(conn)

        rows = conn.execute(
            text("SELECT id, is_conceptual, is_theme, is_integration_point FROM tickets")
        ).fetchall()

    conceptual = {r[0]: r[1] for r in rows}
    themes = {r[0]: r[2] for r in rows}
    integration_points = {r[0] for r in rows if r[3]}

    assert all(v == 0 for v in conceptual.values())
    assert all(v == 0 for v in themes.values())
    assert integration_points == {
        "ms_root_with_child",
        "feat_root_with_child",
        "ms_under_init_with_child",
        "dangling_with_child",
    }


def test_migration_logs_info_counts_and_spanning_root_count(tmp_path: Path, caplog):
    """AC2: logs one INFO line with kind=fix, kind=build, is_integration_point total and
    by work_item_type, and spanning-workspace integration-point root count (logged, never failing).
    """
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        # Integration point 1 (milestone, same workspace): 1 milestone + 1 bug
        _insert_ticket(conn, "ms1", work_item_type="milestone", workspace_id="ws-a")
        _insert_ticket(
            conn, "bug1", work_item_type="bug", workspace_id="ws-a", parent_ticket_id="ms1"
        )
        # Integration point 2 (feature, spans workspaces ws-a -> ws-b): 1 feature + 1 task
        _insert_ticket(conn, "feat1", work_item_type="feature", workspace_id="ws-a")
        _insert_ticket(
            conn, "task1", work_item_type="task", workspace_id="ws-b", parent_ticket_id="feat1"
        )

        with caplog.at_level(logging.INFO):
            migrate(conn)

    info_messages = [rec.getMessage() for rec in caplog.records if rec.levelno == logging.INFO]
    matching = [
        msg
        for msg in info_messages
        if "fix" in msg and "build" in msg and "integration_point" in msg
    ]
    assert len(matching) == 1, f"Expected 1 backfill summary INFO log line, got: {info_messages}"
    line = matching[0]
    # Expected counts: fix=1, build=3, integration_points=2 (milestone=1, feature=1), spanning=1
    assert "1" in line  # fix count / spanning count
    assert "3" in line  # build count
    assert "2" in line  # integration_point total
    assert "milestone" in line
    assert "feature" in line
    assert "span" in line.lower()


def test_migration_handles_parent_cycle_without_hanging(tmp_path: Path):
    """Break pass (AC3): a parent cycle in existing data must not hang the migration."""
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        _insert_ticket(conn, "cyc_a", work_item_type="feature", parent_ticket_id="cyc_b")
        _insert_ticket(conn, "cyc_b", work_item_type="feature", parent_ticket_id="cyc_a")

        migrate(conn)

        rows = dict(conn.execute(text("SELECT id, is_integration_point FROM tickets")).fetchall())
    # Neither node's parent is NULL, an initiative, or missing -> neither is an integration point.
    assert rows == {"cyc_a": 0, "cyc_b": 0}


def test_rerun_after_hand_edits_preserves_kind_and_flags(tmp_path: Path):
    """AC4: backfill runs only when `kind` was absent; re-running leaves hand edits intact."""
    migrate = _find_work_model_migration()
    engine = _fresh_engine(tmp_path)

    with engine.begin() as conn:
        _legacy_schema(conn)
        _insert_ticket(conn, "ms", work_item_type="milestone")
        _insert_ticket(conn, "bug1", work_item_type="bug", parent_ticket_id="ms")
        _insert_ticket(conn, "solo", work_item_type="feature")

        migrate(conn)

        # Hand-edit kind, is_integration_point, is_conceptual, is_theme
        conn.execute(
            text(
                "UPDATE tickets SET kind = 'investigate', is_integration_point = 0, "
                "is_conceptual = 1, is_theme = 1 WHERE id = 'ms'"
            )
        )
        conn.execute(text("UPDATE tickets SET kind = 'scaffold' WHERE id = 'bug1'"))
        conn.execute(text("UPDATE tickets SET is_integration_point = 1 WHERE id = 'solo'"))

        # Re-run migration — must not overwrite any hand-edited column
        migrate(conn)

        rows = {
            r[0]: tuple(r[1:])
            for r in conn.execute(
                text("SELECT id, kind, is_integration_point, is_conceptual, is_theme FROM tickets")
            ).fetchall()
        }

    assert rows == {
        "ms": ("investigate", 0, 1, 1),
        "bug1": ("scaffold", 0, 0, 0),
        "solo": ("build", 1, 0, 0),
    }
