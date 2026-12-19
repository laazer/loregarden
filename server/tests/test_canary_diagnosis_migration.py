"""`workspace_canary_runs` gains the diagnosis a purged failure keeps, and its retry count.

ADD COLUMN only, with defaults an existing row reads correctly: no diagnosis yet
(the settle pass writes it before purging), and no retry spent.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_columns
from loregarden.db.versions import canary_diagnosis
from sqlalchemy import text

NEW_COLUMNS = {"diagnosis", "transient_retries"}


def _legacy_table(conn) -> None:
    conn.execute(text("DROP TABLE IF EXISTS workspace_canary_runs"))
    conn.execute(
        text(
            "CREATE TABLE workspace_canary_runs (id VARCHAR PRIMARY KEY, workspace_id VARCHAR "
            "NOT NULL, night VARCHAR NOT NULL, status VARCHAR NOT NULL DEFAULT 'running', "
            "purge_error VARCHAR NOT NULL DEFAULT '')"
        )
    )


def test_an_old_row_reads_undiagnosed_and_unretried(isolated_db):
    with isolated_db.begin() as conn:
        _legacy_table(conn)
        conn.execute(
            text(
                "INSERT INTO workspace_canary_runs (id, workspace_id, night, status) "
                "VALUES ('r1', 'w1', '2026-12-14', 'failed')"
            )
        )
        canary_diagnosis.m_canary_diagnosis(conn)
        canary_diagnosis.m_canary_diagnosis(conn)  # re-runnable
        row = conn.execute(
            text("SELECT diagnosis, transient_retries FROM workspace_canary_runs")
        ).one()
        added = table_columns(conn, "workspace_canary_runs")
    assert NEW_COLUMNS <= added
    assert list(row) == ["", 0]
