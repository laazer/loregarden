"""Every reviewer's role body points at the declared severity table.

Role bodies are DB-authoritative (`agents/executors/cli.py`: "The executor no
longer reads role_file from the workspace filesystem — the DB is
authoritative"), so editing `agent_context/agents/**` reaches no agent until a
migration copies the new text in. This is that copy, for the six reviewer roles
that carried the sentence this ticket replaces:

- "Report **Critical → High → Medium**; omit Low" (and its two other wordings)
  becomes a pointer at `code_review_rules_v1.md` §*Order and severity*, which is
  now a four-row table saying in words that a Low is skipped whole — not
  downgraded, and not reported under another wording. "Omit Low" alone is
  exactly what a Low re-framed as a Medium walks through.
- static_qa's "Include **all issues**, do not omit anything" ordered the
  opposite of both that table and the per-lane finding budget. Two artefacts
  disagreeing is what an agent resolves at random.

`refresh_role_from_seed` leaves a person-edited body alone unless its sha256 is
declared superseded. static_qa's live body carries a `studio-ui` edit from July
2026; it was compared with the new seed on 2026-12-24 and differs from it by
exactly the two sentences above, so that body (`SUPERSEDED_STATIC_QA`) is
refreshed. Any other edited body is reported and left alone.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261224_review_directive_in_roles"

#: The one sentence every refreshed body carries, and what `refresh_role_from_seed`
#: reads to decide a row is already refreshed. One marker for all six, so a
#: per-slug drift cannot hide behind a per-slug idempotence check.
MARKER = (
    "Severity and what each tier is reported as: `code_review_rules_v1.md` §*Order and severity*."
)

#: static_qa's live body as of 2026-12-24, compared with the new seed by hand:
#: it differs by the Structured Reporting sentence and the "treat all issues as
#: critical" bullet, both of which the seed now carries.
SUPERSEDED_STATIC_QA = frozenset(
    {"525acbaa20aab9a2500d1c0625d8c8e0d458ccc6d33a33a529c45028901592e5"}
)

#: slug -> (seed file, the marker, the person-edited bodies the seed covers).
ROLES: dict[str, RoleRefresh] = {
    "architecture_reviewer": RoleRefresh("agents/misc_agents/architecture_reviewer_v1.md", MARKER),
    "security_reviewer": RoleRefresh("agents/misc_agents/security_reviewer_v1.md", MARKER),
    "static_qa": RoleRefresh("agents/9_static_qa/static_qa_v1.md", MARKER, SUPERSEDED_STATIC_QA),
    "visual_qa": RoleRefresh("agents/misc_agents/visual_qa_v1.md", MARKER),
    "python_reviewer": RoleRefresh("agents/misc_agents/python_reviewer_v1.md", MARKER),
    "gdscript_reviewer": RoleRefresh("agents/common_assets/gdscript_reviewer_v1.md", MARKER),
}


@migration("20261224_review_directive_in_roles", after="20261223_ticket_premises_and_survey_share")
def m_review_directive_in_roles(conn: Connection) -> None:
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
