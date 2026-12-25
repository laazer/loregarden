"""Each run records the instruction-file chain resolved before dispatch.

Nothing is backfilled: old runs keep '' and read back as None (no record),
never as an empty clean chain.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection

_COLUMNS = {
    "instruction_chain_json": (
        "ALTER TABLE agent_runs ADD COLUMN instruction_chain_json TEXT NOT NULL DEFAULT ''"
    )
}


@migration("20261223_run_instruction_chain", after="20261223_ticket_premises_and_survey_share")
def m_run_instruction_chain(conn: Connection) -> None:
    add_columns_if_missing(conn, "agent_runs", _COLUMNS)
