"""The ticket chat turn that checked out an external-harness stage run.

`begin_external_stage` called from a Baxter turn stamps that turn's run id on
the stage run it opens (`AgentRun.checked_out_by_run_id`), so the chat is not
made read-only by a checkout it holds itself. Nothing to backfill: the checkouts
already open have no record of who opened them, and "" keeps today's behaviour
for them (a stage run in flight makes the chat advisory).
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection

_COLUMNS = {
    "checked_out_by_run_id": (
        "ALTER TABLE agent_runs ADD COLUMN checked_out_by_run_id TEXT NOT NULL DEFAULT ''"
    )
}


@migration("20261204_chat_checkout_owner", after="20261203_ticket_no_diff_reason")
def m_chat_checkout_owner(conn: Connection) -> None:
    add_columns_if_missing(conn, "agent_runs", _COLUMNS)
