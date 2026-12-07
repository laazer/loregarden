"""static_qa and the gatekeeper stop re-running what the stage-boundary gate ran.

loregarden's orchestration profile now type-checks at every stage boundary
(mypy on the changed Python, the client's `tsc`), beside the linters and gates
it already ran. The two roles that told an agent to lint and type-check by hand
say instead that the profile's commands already passed: static_qa loses its
Linting & Formatting and Type Safety duties, and the gatekeeper's "Verifying the
work" (`task hooks:server` / `task hooks:client`) becomes "Already checked at
the stage boundary". Role bodies are DB-authoritative, so the seeds are copied
in here.

Both live bodies carry Studio edits (`studio-ui` versions from July 2026), which
`refresh_role_from_seed` otherwise leaves alone. They were compared with the
seeds by hand on 2026-12-07: the gatekeeper's live body differs from its seed
by one trailing blank line, and static_qa's lacks only the seed's later section
*A check that examined nothing*. Those exact bodies (`SUPERSEDED`, by sha256)
are refreshed; any other edited body is reported and left alone.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261207_type_checks_at_the_boundary"
MARKER = "## Already checked at the stage boundary"
#: slug -> (seed file, the live bodies as of 2026-12-07 the seed already covers).
ROLES = {
    "static_qa": (
        "agents/9_static_qa/static_qa_v1.md",
        frozenset({"b1abb73b2ac9fe99dfea52cf3a73e3052eb1a5f8187bf5227d37cb752b6fa2e0"}),
    ),
    "gatekeeper": (
        "agents/15_gatekeeper_review/gatekeeper_review_v1.md",
        frozenset({"a0ab455df6d0ec02cd8d057dc3904d98b7e2321335439412ce425707229e85aa"}),
    ),
}


@migration("20261207_type_checks_at_the_boundary", after="20261206_provider_fallback_chain")
def m_type_checks_at_the_boundary(conn: Connection) -> None:
    for slug, (role_file, superseded) in ROLES.items():
        refresh_role_from_seed(
            conn,
            migration_id=MIGRATION_ID,
            slug=slug,
            role_file=role_file,
            marker=MARKER,
            superseded_bodies=superseded,
        )
