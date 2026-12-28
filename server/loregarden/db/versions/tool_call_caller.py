"""Who made each recorded MCP tool call (`mcp_tool_calls.caller`).

769 ticket edits by 2026-12-17 were recorded with no run and nothing else, so
they could not be told apart: a terminal session, a chat turn, a person's tool.
Adds `caller` (what kind of client) and `caller_ref` (the id that traces the
call back: a run, a chat turn, a Claude Code session's transcript). Rows before
them say "" (unknown), which is what they are.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261217_tool_call_caller", after="20261217_criteria_one_per_class")
def m_tool_call_caller(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "mcp_tool_calls",
        {
            "caller": "ALTER TABLE mcp_tool_calls ADD COLUMN caller VARCHAR NOT NULL DEFAULT ''",
            "caller_ref": "ALTER TABLE mcp_tool_calls ADD COLUMN "
            "caller_ref VARCHAR NOT NULL DEFAULT ''",
        },
    )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_mcp_tool_calls_caller_ref ON mcp_tool_calls (caller_ref)"
    )
