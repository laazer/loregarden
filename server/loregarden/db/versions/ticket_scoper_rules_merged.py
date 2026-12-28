"""`ticket_scoper` gets the seed's sections back, with its July edit's intent merged in.

The live row carried a person's Studio edit from 2026-07-22: ask at most one
round of 2-3 questions, prefer a stated assumption to a question a default
answers, and a `suggested_agent` output hint. The seed then moved on without it
(`migrations_role_refresh` leaves a person-edited body alone): #881 made the
scoper interview the operator until the scope is complete, #1105 added "Where
the work lands", #1281 the ticket-template line. Restoring those next to the
one-round rule would have told the agent two opposite things.

So the seed now carries both intents: interview with no round cap, but only for
a decision the operator alone can make that changes the hierarchy, the scope or
a criterion; take a sensible default as a stated assumption; implementation
detail is not a question. `suggested_agent` stays out: the seed dropped it on
purpose (#44) and nothing reads it.

Via `refresh_role_from_seed`, overwriting only the exact July body, as it stands
once `20261219_stage_outcome_restored` has appended its outcome section
(`SUPERSEDED`, compared line by line against the seed on 2026-12-19). Any other
edit is reported and left alone.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261219_ticket_scoper_rules_merged"

#: sha256 of the live body after `20261219_stage_outcome_restored`.
SUPERSEDED = frozenset({"89637058dc9f02df90ad955a8812ffb22c33a896c94afe0f2a0877fb72d08966"})

#: slug -> seed file, the sentence only the merged seed carries, the body it replaces.
ROLES: dict[str, RoleRefresh] = {
    "ticket_scoper": RoleRefresh(
        "agents/misc_agents/ticket_scoper_v1.md",
        "A question earns its place only when the operator alone can answer it",
        SUPERSEDED,
    ),
}


@migration("20261219_ticket_scoper_rules_merged", after="20261219_stage_outcome_restored")
def m_ticket_scoper_rules_merged(conn: Connection) -> None:
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
