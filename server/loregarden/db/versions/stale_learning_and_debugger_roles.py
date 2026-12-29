"""The learning and debugger roles reach the live rows as their seed files read.

`learning_v1.md` stopped sending the agent to `project_board/CHECKPOINTS.md`,
which does not exist, and `debugger_v1.md` stopped naming the old reload
sentinel, but neither edit came with a refresh, so the rows agents run from kept
the old text. Via `refresh_role_from_seed`: a row a person has edited is
reported, not overwritten.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261229_stale_learning_and_debugger_roles"
#: (slug, seed file, a line only the new text has)
ROLES: dict[str, RoleRefresh] = {
    "learning": RoleRefresh("agents/9_learning/learning_v1.md", "checkpoint_protocol_v1.md"),
    "debugger": RoleRefresh("agents/misc_agents/debugger_v1.md", "./scripts/reload-backend.sh"),
}


@migration("20261229_stale_learning_and_debugger_roles", after="20261229_symbol_map_watermarks")
def m_stale_learning_and_debugger_roles(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
