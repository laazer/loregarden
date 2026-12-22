"""The visual-QA role fits under `ROLE_BODY_CAP` again.

The live body was 12,059 chars (12,078 once its threshold tokens resolve) against
the 12,000 cap, so every `visual_qa` prompt was cut at a section boundary and
lost `## Restrictions` and `## Stage outcome (required)`. The seed had been trimmed
since, but no migration copied it in, and it was still within a few dozen chars of
the cap. The seed is now trimmed further and this refreshes the row. Via
`refresh_role_from_seed`: a row a person has edited is reported, not overwritten.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261215_visual_qa_role_under_cap"

#: slug -> seed file and the heading only the trimmed seed carries.
ROLES: dict[str, RoleRefresh] = {
    "visual_qa": RoleRefresh(
        "agents/misc_agents/visual_qa_v1.md",
        "## Rules for every capture",
    ),
}


@migration("20261215_visual_qa_role_under_cap", after="20261215_capacity_in_server_heartbeat")
def m_visual_qa_role_under_cap(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
