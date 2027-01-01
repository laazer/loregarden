"""The spec role learns that a built ticket reopens only for what it answers for.

`services.late_findings` refuses the other amends. The role's table still said a gap in
the tests a ticket built is always an amend, which the tool now refuses once
implement has passed.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261231_late_findings_defer"

ROLES: dict[str, RoleRefresh] = {
    "spec": RoleRefresh("agents/2_spec/spec_v1.md", "the ticket is built, and an amend"),
}


@migration("20261231_late_findings_defer", after="20261230_agent_run_digests")
def m_late_findings_defer(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
