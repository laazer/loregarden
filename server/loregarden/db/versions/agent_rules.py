"""Stored agent-rule records for Agent Studio's Rules tab.

Break counts are computed on read, so the table holds no count column. The
migration guards its own CREATE so a database `create_all` already built is a
no-op.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_TABLE = (
    "CREATE TABLE agent_rules ("
    "id VARCHAR NOT NULL PRIMARY KEY, "
    "every_agent BOOLEAN NOT NULL DEFAULT 0, "
    "agent_slug VARCHAR NOT NULL DEFAULT '', "
    "source_kind VARCHAR NOT NULL, "
    "text VARCHAR NOT NULL, "
    "stopped_by VARCHAR NOT NULL, "
    "matcher_json VARCHAR, "
    "reviewer_only BOOLEAN NOT NULL DEFAULT 0, "
    "guard_key VARCHAR NOT NULL DEFAULT '', "
    "created_at DATETIME NOT NULL"
    ")"
)

_INDEXES = {
    "ix_agent_rules_every_agent": "CREATE INDEX ix_agent_rules_every_agent ON agent_rules (every_agent)",
    "ix_agent_rules_agent_slug": "CREATE INDEX ix_agent_rules_agent_slug ON agent_rules (agent_slug)",
    "ix_agent_rules_source_kind": "CREATE INDEX ix_agent_rules_source_kind ON agent_rules (source_kind)",
}


@migration("20261229_agent_rules", after="20261229_studio_prompt_history")
def m_agent_rules(conn: Connection) -> None:
    if not table_exists(conn, "agent_rules"):
        conn.execute(text(_TABLE))
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
