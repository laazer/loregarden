"""A run's document spend, its tree scans, and the skill that reads both.

`run_retrievals` starts empty and the two `agent_runs` columns start unstamped:
an old run's scans are unknown, and a backfill would read every transcript ever
kept to count work nobody can change.

`absorb-adapt` gains a line naming the new columns. Its live row is a copy of
the file, which an edit to the file does not reach (`resync_method_skills`).
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, index_exists, table_exists
from loregarden.db.versions import migration
from loregarden.db.versions.resync_method_skills import resync_skill
from sqlalchemy import Connection, text


@migration("20261221_retrieval_budget", after="20261221_interrupted_runs_say_so")
def m_retrieval_budget(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "tree_scans_json": (
                "ALTER TABLE agent_runs ADD COLUMN tree_scans_json VARCHAR NOT NULL DEFAULT '[]'"
            ),
            "tree_scans_recorded_at": (
                "ALTER TABLE agent_runs ADD COLUMN tree_scans_recorded_at DATETIME"
            ),
        },
    )
    if not table_exists(conn, "run_retrievals"):
        conn.execute(
            text(
                "CREATE TABLE run_retrievals ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "run_id VARCHAR NOT NULL REFERENCES agent_runs(id), "
                "step VARCHAR NOT NULL, "
                "detail VARCHAR NOT NULL DEFAULT '', "
                "documents_granted INTEGER NOT NULL DEFAULT 0, "
                "documents_refused INTEGER NOT NULL DEFAULT 0, "
                "budget INTEGER NOT NULL, "
                "created_at DATETIME NOT NULL"
                ")"
            )
        )
    for column in ("run_id", "created_at"):
        name = f"ix_run_retrievals_{column}"
        if not index_exists(conn, name):
            conn.execute(text(f"CREATE INDEX {name} ON run_retrievals ({column})"))
    if table_exists(conn, "skills") and table_exists(conn, "skill_versions"):
        resync_skill(conn, "absorb-adapt", "Resynced to agent_context/skills (read budget)")
