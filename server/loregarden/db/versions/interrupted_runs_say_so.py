"""Runs a reload killed mid-turn say `interrupted`, not `not_run`.

`agents.usage_absent` now reads a run's streamed log for proof an agent was live.
Before that, a killed run whose reply had not reached `stdout` was closed as
NOT_RUN: 4 rows on the live database on 2026-12-21, one of them the merge turn
`integration_merge_runs_record_their_usage` still reported.

Only a run settled with the interruption message, and only where its own log shows
an agent, by the same lines `usage_absent` reads. A never-started run keeps NOT_RUN.
A database without the columns this reads holds no row it could have mislabelled.
The values are literals: a migration means what it meant the day it was written.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_columns
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_INTERRUPTED_MESSAGE = (
    "Agent run interrupted before completion (server reload or worker stopped). "
    "Re-run the stage to continue."
)

#: What the statement reads, by table. An absent table has no columns.
_READS = {
    "agent_runs": {"id", "status", "stderr", "usage_status"},
    "run_log_lines": {"run_id", "tag", "text"},
}


@migration("20261221_interrupted_runs_say_so", after="20261220_stable_criterion_ids")
def m_interrupted_runs_say_so(conn: Connection) -> None:
    if not all(columns <= table_columns(conn, table) for table, columns in _READS.items()):
        return
    conn.execute(
        text(
            "UPDATE agent_runs SET usage_status = 'interrupted' "
            "WHERE usage_status = 'not_run' AND status = 'failed' AND stderr = :message "
            "AND EXISTS (SELECT 1 FROM run_log_lines line WHERE line.run_id = agent_runs.id "
            "AND (line.tag IN ('TOOL', 'OUT', 'THINK') OR (line.tag = 'SYS' "
            "AND (line.text LIKE 'session init%' OR line.text LIKE 'codex thread%'))))"
        ),
        {"message": _INTERRUPTED_MESSAGE},
    )
