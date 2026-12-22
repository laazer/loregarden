"""The initiative planner may add milestones and tickets when the operator asks.

Asked in an initiative's chat to add work under it, the planner answered "I
can't cut tickets from this role": its body said it never creates or edits
tickets, and its tool list offered nothing that writes one. The grant now
carries the ticket writes (`INITIATIVE_PLANNER_MCP_TOOLS`), and the seed carries
*How you expand the initiative*; this copies the seed in. Via
`refresh_role_from_seed`: a row a person has edited is reported, not overwritten.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261202_planner_expands_initiative"
SLUG = "initiative_planner"
ROLE_FILE = "agents/misc_agents/initiative_planner_v1.md"
MARKER = "## How you expand the initiative"

#: The one slug this migration refreshes, in the shape every
#: `refresh_role_from_seed` caller exports: the three constants above, grouped.
ROLES: dict[str, RoleRefresh] = {SLUG: RoleRefresh(ROLE_FILE, MARKER)}


@migration("20261202_planner_expands_initiative", after="20261201_drop_cycles")
def m_planner_expands_initiative(conn: Connection) -> None:
    # `refresh_role_from_seed` returns without writing when the agent tables are absent.
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
