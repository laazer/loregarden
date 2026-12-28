"""After an amend, the verifier settles only the new criteria.

Refreshes `verifier` from its seed, which now says to settle only the criteria a
"the scope was amended" section lists (`services.amend_brief`). Via
`refresh_role_from_seed`: a row a person has edited is reported, not overwritten.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261216_verifier_settles_amended_only"
SLUG = "verifier"
ROLE_FILE = "agents/misc_agents/verifier_v1.md"
MARKER = 'If your prompt has a "the scope was amended" section'

ROLES: dict[str, RoleRefresh] = {SLUG: RoleRefresh(ROLE_FILE, MARKER)}


@migration("20261216_verifier_settles_amended_only", after="20261215_visual_qa_role_under_cap")
def m_verifier_settles_amended_only(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
