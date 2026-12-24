"""Drive: an initiative's triage thread wakes itself when the initiative stalls.

Four columns on ``initiative_plans`` (the switch, when it was turned on, why it
turned itself off, and the stall conditions already woken for) and the
``initiative_drive_wakes`` log. Every existing plan gets Drive off, which is
what it was. The statements guard themselves, so a second run is a no-op.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_COLUMNS = {
    "drive": "ALTER TABLE initiative_plans ADD COLUMN drive BOOLEAN NOT NULL DEFAULT 0",
    "drive_since": "ALTER TABLE initiative_plans ADD COLUMN drive_since DATETIME",
    "drive_stopped_reason": (
        "ALTER TABLE initiative_plans ADD COLUMN drive_stopped_reason VARCHAR NOT NULL DEFAULT ''"
    ),
    "drive_seen_json": (
        "ALTER TABLE initiative_plans ADD COLUMN drive_seen_json VARCHAR NOT NULL DEFAULT '[]'"
    ),
}

_TABLE = (
    "CREATE TABLE initiative_drive_wakes ("
    "id VARCHAR NOT NULL PRIMARY KEY, "
    "initiative_id VARCHAR NOT NULL REFERENCES tickets(id), "
    "chat_session_id VARCHAR REFERENCES baxter_chat_sessions(id), "
    "assistant_message_id VARCHAR REFERENCES baxter_chat_messages(id), "
    "run_id VARCHAR REFERENCES agent_runs(id), "
    '"trigger" VARCHAR(16), '
    "conditions_json VARCHAR NOT NULL DEFAULT '[]', "
    "outcome VARCHAR(19) NOT NULL DEFAULT 'running', "
    "moves_json VARCHAR NOT NULL DEFAULT '[]', "
    "ledger_before_json VARCHAR NOT NULL DEFAULT '{}', "
    "ledger_after_json VARCHAR NOT NULL DEFAULT '{}', "
    "note VARCHAR NOT NULL DEFAULT '', "
    "created_at DATETIME NOT NULL, "
    "settled_at DATETIME"
    ")"
)

_INDEXES = {
    "ix_initiative_drive_wakes_initiative_id": (
        "CREATE INDEX ix_initiative_drive_wakes_initiative_id "
        "ON initiative_drive_wakes (initiative_id)"
    ),
    "ix_initiative_drive_wakes_assistant_message_id": (
        "CREATE INDEX ix_initiative_drive_wakes_assistant_message_id "
        "ON initiative_drive_wakes (assistant_message_id)"
    ),
    "ix_initiative_drive_wakes_outcome": (
        "CREATE INDEX ix_initiative_drive_wakes_outcome ON initiative_drive_wakes (outcome)"
    ),
    "ix_initiative_drive_wakes_created_at": (
        "CREATE INDEX ix_initiative_drive_wakes_created_at ON initiative_drive_wakes (created_at)"
    ),
}


@migration("20261212_initiative_drive", after="20261210_workflow_gate_commands")
def m_initiative_drive(conn: Connection) -> None:
    if table_exists(conn, "initiative_plans"):
        add_columns_if_missing(conn, "initiative_plans", _COLUMNS)
    if not table_exists(conn, "initiative_drive_wakes"):
        conn.execute(text(_TABLE))
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
