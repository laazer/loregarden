"""The planner checks its ticket's claims; the surveyor may not outgrow a ticket.

`attach_artifact` now refuses a plan without `premises_checked`
(`services.plan_premises`), and `survey_write` refuses criteria that would leave
surveys with more of a ticket than its author wrote (`reference_survey.scope_share`).
Without this, both agents would learn the rule from a refusal. The rule is in the
planner's role, not the plan skills: those sit within 100 characters of the
3,000-character skill cap, and the planner is who attaches a plan with any of them.

The surveyor's live body had also drifted from its seed: it lacked the seed's
paragraph on filing a finding no ticket owns.

Via `refresh_role_from_seed`: a row a person has edited is reported, not overwritten.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261223_ticket_premises_and_survey_share"

ROLES: dict[str, RoleRefresh] = {
    "planner": RoleRefresh("agents/1_planner/planner_v1.md", "premises_checked"),
    "reference_surveyor": RoleRefresh(
        "agents/misc_agents/reference_surveyor_v1.md",
        "more of a ticket than its author did",
    ),
}


@migration("20261223_ticket_premises_and_survey_share", after="20261219_edited_roles_restored")
def m_ticket_premises_and_survey_share(conn: Connection) -> None:
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
