"""Spec writes one criterion per class; ui-design writes one criterion for its decisions.

Refreshes `spec` and `ui-design-decision` from their seeds. Spec was told to write
"a criterion per place" a defect lives, and ui-design to put every design decision
on the ticket as its own criterion; by 2026-12-17, 73% of the tickets ui-design
wrote to were at the 12-criterion cap. Via `refresh_role_from_seed`: a row a
person has edited is reported, not overwritten.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261217_criteria_one_per_class"

ROLES: dict[str, RoleRefresh] = {
    "spec": RoleRefresh("agents/2_spec/spec_v1.md", "**Name the class, in one criterion.**"),
    "ui-design-decision": RoleRefresh(
        "agents/misc_agents/ui_design_decision_v1.md",
        "**The ticket gains at most ONE criterion** for them",
    ),
}


@migration("20261217_criteria_one_per_class", after="20261217_finding_intake")
def m_criteria_one_per_class(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
