"""What each finished run did, kept apart from its transcript.

Starts empty: `run_digest_invariant` reads the runs already here, a batch a pass,
and until it has read one that run is reported as not measured.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_columns, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_TABLE = (
    "CREATE TABLE agent_run_digests ("
    "run_id VARCHAR NOT NULL PRIMARY KEY REFERENCES agent_runs (id) ON DELETE CASCADE, "
    "digest_version INTEGER NOT NULL, "
    "empty BOOLEAN NOT NULL, "
    "has_report BOOLEAN NOT NULL, "
    "stopped_by_check BOOLEAN NOT NULL, "
    "background VARCHAR NOT NULL, "
    "written_json VARCHAR NOT NULL, "
    "guards_json VARCHAR NOT NULL, "
    "commands_json VARCHAR NOT NULL"
    ")"
)
INDEXED = (
    "agent_id",
    "status",
    "id",
    "stage_key",
    "start_repo_path",
    "started_at",
    "finished_at",
    "changed_paths_recorded_at",
    "changed_paths_json",
    "run_code",
    "ticket_id",
)


@migration("20261230_agent_run_digests", after="20261230_agent_rule_checks")
def m_agent_run_digests(conn: Connection) -> None:
    # Guarded on the columns too: this chain is replayed over partial databases.
    if not set(INDEXED) <= table_columns(conn, "agent_runs"):
        return
    if not table_exists(conn, "agent_run_digests"):
        conn.execute(text(_TABLE))
    if not index_exists(conn, "ix_agent_runs_rule_reads"):
        conn.execute(
            text(f"CREATE INDEX ix_agent_runs_rule_reads ON agent_runs ({', '.join(INDEXED)})")
        )
