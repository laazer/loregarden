"""The two gatekeepers may write the failing test their reject stands on.

The stage-report contract admits a judging agent's reject only on a blocking
finding that names a failing test it wrote, or a written `judgment`
(`stage_report.Finding.missing_parts`), and `finding_bar.JUDGING_AGENTS` lists
both gatekeepers. Their role bodies still said they never modify tests, so an
obedient gatekeeper could only ever offer a judgment where a test was possible.
The review lenses already carry the exception ("Read-only, except the test a
blocking finding names"); this gives the gatekeepers the same one.

Role bodies are DB-authoritative, so the seed edit reaches no live agent until
this copies it in. The marker is drawn from the text this change adds.

`gatekeeper` carries three `studio-ui` versions, so the person-gate would leave
it behind. Its live body was read (read-only) on 2026-12-09 and is byte-equal to
the seed file on `origin/main` at 96bdfc2e1: the seed already holds every edit,
so that body's sha256 is listed as superseded and refreshed like an unedited one.
Any other hand-edited body is still left alone and reported.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261209_gatekeepers_may_write_a_findings_test"

_MARKER = "except the failing test a blocking finding names"

#: (slug, seed role file, the new rule's own sentinel), one per role whose rule changed.
REFRESHES: tuple[tuple[str, str, str], ...] = (
    ("gatekeeper", "agents/15_gatekeeper_review/gatekeeper_review_v1.md", _MARKER),
    ("ac_gatekeeper", "agents/acceptance_criteria_gatekeeper.md", _MARKER),
)


#: Bodies a person edited that the seed already carries in full (see the docstring).
SUPERSEDED: dict[str, frozenset[str]] = {
    "gatekeeper": frozenset({"a21bb89f65da6f603ebce0b9ef63036ae6c6c985bfe4f68adef6a8df615c07af"}),
}


@migration(
    "20261209_gatekeepers_may_write_a_findings_test",
    after="20261209_sprite_batch_reviews_rendered_assets",
)
def m_gatekeepers_may_write_a_findings_test(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, role_file, marker in REFRESHES:
        refresh_role_from_seed(
            conn,
            migration_id=MIGRATION_ID,
            slug=slug,
            role_file=role_file,
            marker=marker,
            superseded_bodies=SUPERSEDED.get(slug, frozenset()),
        )
