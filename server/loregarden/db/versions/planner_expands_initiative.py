"""The initiative planner may add milestones and tickets when the operator asks.

Asked in an initiative's chat to add work under it, the planner answered "I
can't cut tickets from this role": its body said it never creates or edits
tickets, and its tool list offered nothing that writes one. The grant now
carries the ticket writes (`INITIATIVE_PLANNER_MCP_TOOLS`), and the seed carries
*How you expand the initiative*; this copies the seed in. Via
`refresh_role_from_seed`: a row a person has edited is reported, not overwritten.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261202_planner_expands_initiative"
SLUG = "initiative_planner"
ROLE_FILE = "agents/misc_agents/initiative_planner_v1.md"
MARKER = "## How you expand the initiative"


@migration("20261202_planner_expands_initiative", after="20261201_drop_cycles")
def m_planner_expands_initiative(conn: Connection) -> None:
    # `refresh_role_from_seed` returns without writing when the agent tables are absent.
    refresh_role_from_seed(
        conn, migration_id=MIGRATION_ID, slug=SLUG, role_file=ROLE_FILE, marker=MARKER
    )
