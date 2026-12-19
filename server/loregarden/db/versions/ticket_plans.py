"""The table a chat's proposed ticket plan is held in. See `models.domain.ticket_plan_tables`.

It starts empty: plans were Ticket Studio sessions before it, and those stay
where they are. Each statement guards itself, so a rerun is a no-op.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_INDEXES = {
    "ix_ticket_plans_chat_session_id": (
        "CREATE INDEX ix_ticket_plans_chat_session_id ON ticket_plans (chat_session_id)"
    ),
    "ix_ticket_plans_workspace_id": (
        "CREATE INDEX ix_ticket_plans_workspace_id ON ticket_plans (workspace_id)"
    ),
    "ix_ticket_plans_status": "CREATE INDEX ix_ticket_plans_status ON ticket_plans (status)",
}


@migration("20261218_ticket_plans", after="20261217_tree_publish_claims")
def m_ticket_plans(conn: Connection) -> None:
    if not table_exists(conn, "ticket_plans"):
        conn.execute(
            text(
                "CREATE TABLE ticket_plans ("
                "id VARCHAR NOT NULL PRIMARY KEY, "
                "chat_session_id VARCHAR NOT NULL REFERENCES baxter_chat_sessions(id), "
                "workspace_id VARCHAR NOT NULL REFERENCES workspaces(id), "
                "parent_ticket_id VARCHAR REFERENCES tickets(id), "
                "title VARCHAR NOT NULL DEFAULT '', "
                "brief VARCHAR NOT NULL DEFAULT '', "
                "status VARCHAR(10) NOT NULL DEFAULT 'draft', "
                "draft_json VARCHAR NOT NULL DEFAULT '[]', "
                "documents_json VARCHAR NOT NULL DEFAULT '[]', "
                "plan_workspaces_json VARCHAR NOT NULL DEFAULT '[]', "
                "commit_ledger_json VARCHAR NOT NULL DEFAULT '{}', "
                "created_at DATETIME NOT NULL, "
                "updated_at DATETIME NOT NULL"
                ")"
            )
        )
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
