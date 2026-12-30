"""The checks an operator puts on an agent's rules, and which of them a run had.

Both tables start empty: landing this turns no check on.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_TABLES = {
    "agent_rule_checks": (
        "CREATE TABLE agent_rule_checks ("
        "id VARCHAR NOT NULL PRIMARY KEY, "
        "rule_id VARCHAR NOT NULL REFERENCES agent_rules (id), "
        "agent_slug VARCHAR NOT NULL DEFAULT '', "
        "kind VARCHAR NOT NULL, "
        "patterns_json VARCHAR NOT NULL, "
        "exceptions_json VARCHAR NOT NULL DEFAULT '[]', "
        "on_break VARCHAR NOT NULL, "
        "enabled BOOLEAN NOT NULL DEFAULT 1, "
        "created_at DATETIME NOT NULL, "
        "updated_at DATETIME NOT NULL"
        ")"
    ),
    "agent_run_rule_checks": (
        "CREATE TABLE agent_run_rule_checks ("
        "run_id VARCHAR NOT NULL PRIMARY KEY REFERENCES agent_runs (id), "
        "checks_json VARCHAR NOT NULL, "
        "restored_paths_json VARCHAR NOT NULL DEFAULT '[]', "
        "sent_back BOOLEAN NOT NULL DEFAULT 0, "
        "stood BOOLEAN NOT NULL DEFAULT 0"
        ")"
    ),
}

_INDEXES = {
    "uq_agent_rule_checks_rule_agent": (
        "CREATE UNIQUE INDEX uq_agent_rule_checks_rule_agent "
        "ON agent_rule_checks (rule_id, agent_slug)"
    ),
    "ix_agent_rule_checks_agent_slug": (
        "CREATE INDEX ix_agent_rule_checks_agent_slug ON agent_rule_checks (agent_slug)"
    ),
}


@migration("20261230_agent_rule_checks", after="20261229_agent_rules")
def m_agent_rule_checks(conn: Connection) -> None:
    for name, ddl in _TABLES.items():
        if not table_exists(conn, name):
            conn.execute(text(ddl))
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
