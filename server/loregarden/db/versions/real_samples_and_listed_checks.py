"""The test designer samples real recorded data; the full-stack implementer runs the listed checks.

`test_designer` gains *Samples from real data*. `fullstack_implementer` drops its
own copy of the check commands for the list its run context now carries
(`agents.finish_checks_context`), which is read from the gate's configuration.

Via `refresh_role_from_seed`: a row a person has edited is reported, not
overwritten.
"""

from __future__ import annotations

from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261230_real_samples_and_listed_checks"

ROLES: dict[str, RoleRefresh] = {
    "test_designer": RoleRefresh(
        "agents/3_test_designer/test_designer_v1.md", "## Samples from real data"
    ),
    FULLSTACK_AGENT_ID: RoleRefresh(
        "agents/6_fullstack_implementer/fullstack_implementer_v1.md",
        "Your run context lists them under *Checks that run after you report*",
    ),
}


@migration("20261230_real_samples_and_listed_checks", after="20261230_fullstack_workflow")
def m_real_samples_and_listed_checks(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
