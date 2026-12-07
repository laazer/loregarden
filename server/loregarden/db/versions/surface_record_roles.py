"""Two roles are told what the surface record now holds them to.

The design output names the files it governs, the surface's mode and the bound
of its own authority (`ux_answers.missing_ux_answers`), and the visual lane
amends that same record with what it measured rather than reporting beside it
(`visual_qa_result.missing_visual_qa_result`). Both holds are live in every
workspace from the moment they land.

Role bodies are DB-authoritative, so editing `agent_context/agents/**` reaches
no live agent until a migration copies the new text in. A hold whose agent has
never been told about it is learned by being sent back, once per ticket, which
costs the same as the defect.

**The sentinels are drawn from the text THIS change adds.** `refresh_role_from_seed`
is marker-gated, so a marker already present in every live row gates the refresh
on a condition that is already met: the migration runs, writes nothing, logs
nothing, and the rule reaches nobody. `20261203_visual_lane_records_its_result`
keyed these same two roles on `` `state_copy`, one entry per state, all five ``
and on `loregarden_record_visual_qa_result`, and both are satisfied today.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261206_surface_record_roles"

#: (slug, seed role file, the new section's own sentinel). One entry per role
#: whose rules changed, and no others: a third slug here is a role body rewritten
#: by a migration nothing asked for.
REFRESHES: tuple[tuple[str, str, str], ...] = (
    (
        "ui-design-decision",
        "agents/misc_agents/ui_design_decision_v1.md",
        "persuade | operate | read | experience",
    ),
    (
        "visual_qa",
        "agents/misc_agents/visual_qa_v1.md",
        "Amend the design record — do not report beside it",
    ),
)


@migration("20261206_surface_record_roles", after="20261206_provider_fallback_chain")
def m_surface_record_roles(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, role_file, marker in REFRESHES:
        refresh_role_from_seed(
            conn, migration_id=MIGRATION_ID, slug=slug, role_file=role_file, marker=marker
        )
