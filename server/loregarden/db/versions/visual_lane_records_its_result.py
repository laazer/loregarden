"""Two roles are told about the record their stage now does not pass without.

`stage_verdict` holds a claimed pass that left no conforming record: the
`visual_qa` lane's (`visual_qa_result.missing_visual_qa_result`, agent-scoped so
the other three review lanes are untouched), and a UI design output that decided
no state copy or argued no number (`ux_answers.missing_ux_answers`). Both are
live in every workspace from the moment they land.

A hold whose agent has never been told about it is learned by being sent back,
once per ticket, which is the same cost as the defect. The seeds say the rule
now; this copies them into the live rows, through `refresh_role_from_seed`, so a
row a person has edited is reported rather than overwritten.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261203_visual_lane_records_its_result"

#: slug -> (seed role file, the section's own sentinel). Checked for by a marker
#: rather than by whole-body comparison, so an operator who has reworded the
#: file around it is not overwritten for a change that does not matter.
ROLES: dict[str, RoleRefresh] = {
    "visual_qa": RoleRefresh(
        "agents/misc_agents/visual_qa_v1.md",
        "loregarden_record_visual_qa_result",
    ),
    "ui-design-decision": RoleRefresh(
        "agents/misc_agents/ui_design_decision_v1.md",
        "`state_copy`, one entry per state, all five",
    ),
}


@migration("20261203_visual_lane_records_its_result", after="20261202_planner_expands_initiative")
def m_visual_lane_records_its_result(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
