"""Built-in roles point at the shared UX and review docs instead of carrying copies.

`visual_qa` (16,364 chars live on 2026-12-10) and `ui-design-decision` (14,017) ran past
`ROLE_BODY_CAP` (12,000), and the prompt builder sliced both before its truncation
reporting saw them: each lost its `## Stage outcome` instructions, and `visual_qa` its
`## Reporting` section, with nothing recorded (lg-workflow-integrity-3240). They were
long because they repeated doctrine CLAUDE.md also carried. That doctrine now lives once,
in `agent_context/agents/common_assets/ux_surfaces_v1.md` and `code_review_rules_v1.md`,
and the seeds point at it. Role bodies are DB-authoritative, so the seeds are copied in
here.

Person-gated as `refresh_role_from_seed` always is. Only `static_qa` carries a person's
edit (`studio-ui`, July 2026), and its live body was compared on 2026-12-10 and found
identical to its seed before this change; that exact body (`superseded`, by sha256) is
refreshed. Any other edited body is reported and left alone.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261210_role_doctrine_to_common_assets"

#: In no live body before this migration: the shared doc it points at is new.
UX_DOC = "common_assets/ux_surfaces_v1.md"

#: slug -> (seed file, marker only the new seed carries, live bodies the new seed covers).
ROLES: dict[str, tuple[str, str, frozenset[str]]] = {
    "ui-design-decision": (
        "agents/misc_agents/ui_design_decision_v1.md",
        UX_DOC,
        frozenset(),
    ),
    "visual_qa": (
        "agents/misc_agents/visual_qa_v1.md",
        UX_DOC,
        frozenset(),
    ),
    "frontend_implementer": (
        "agents/6_frontend_implementer/frontend_implementer_v1.md",
        "**User-facing surfaces:** Before changing anything a person sees",
        frozenset(),
    ),
    "backend_implementer": (
        "agents/5_backend_implementer/backend_implementer_v1.md",
        "**Code rules:** Read the Python section",
        frozenset(),
    ),
    "static_qa": (
        "agents/9_static_qa/static_qa_v1.md",
        "**Review rules:** Read",
        frozenset({"daf21980bd7ae628e889c590e0a6cdf5dbb3a3bb65ab092c471d873d565b7614"}),
    ),
    "architecture_reviewer": (
        "agents/misc_agents/architecture_reviewer_v1.md",
        "**Review rules:** Read",
        frozenset(),
    ),
    "security_reviewer": (
        "agents/misc_agents/security_reviewer_v1.md",
        "**Review rules:** Read",
        frozenset(),
    ),
}


@migration("20261210_role_doctrine_to_common_assets", after="20261210_drop_dead_feature_tables")
def m_role_doctrine_to_common_assets(conn: Connection) -> None:
    for slug, (role_file, marker, superseded) in ROLES.items():
        refresh_role_from_seed(
            conn,
            migration_id=MIGRATION_ID,
            slug=slug,
            role_file=role_file,
            marker=marker,
            superseded_bodies=superseded,
        )
