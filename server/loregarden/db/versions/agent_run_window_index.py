"""An index for the contention window: `agent_runs (workspace_id, started_at)`.

`run_concurrency.runs_writing_tree` narrows to the gate command's window in
SQL, and the gate asks twice per command. Without this index that predicate is
a full scan of a table carrying `stdout` inline — which measured slower than
the Python-side filter it replaced. See `models.domain.tables.AgentRun`, which
declares the same index so a fresh database gets it from `create_all`; this is
what puts it on the databases this control plane already runs against.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_columns, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

INDEXED = ("workspace_id", "started_at")


@migration("20261225_agent_run_window_index", after="20261224_ticket_waits_pull_request")
def m_agent_run_window_index(conn: Connection) -> None:
    # Guarded on the table AND its two columns: this chain is replayed over
    # partially built databases, where `agent_runs` may not exist yet or may
    # still be the older shape that predates `workspace_id`.
    if not table_exists(conn, "agent_runs"):
        return
    if not set(INDEXED) <= table_columns(conn, "agent_runs"):
        return
    if not index_exists(conn, "ix_agent_runs_workspace_started"):
        conn.execute(
            text(
                "CREATE INDEX ix_agent_runs_workspace_started "
                "ON agent_runs (workspace_id, started_at)"
            )
        )
