"""Static QA's checks move into the architecture review, and its lane leaves the review stage.

In the 30 days to 2026-12-30 the static QA lane ran 237 times on
`studio-loregarden-tdd-v3`, rejected 19 times, and was the only lane to reject in
4 of 253 review rounds. The gates already run what it was built to check. What
they cannot see (dependencies, policy a workspace's profile does not run, a check
that examined nothing) is now in the architecture reviewer's role.

The agent stays registered: other workflows still run it.

`spec` is refreshed too: its table says what an `amend` reruns, and that is now
implement onward (`scope_round._reopen_for_amend`).

Open tickets on the version published before this one move up with their statuses
intact, except one at its review stage, whose lanes may already be dispatched.
"""

from __future__ import annotations

import json
import logging

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from loregarden.db.versions.fullstack_implementer_route import TEMPLATE as V3
from loregarden.db.versions.fullstack_workflow import TEMPLATE as FULLSTACK
from sqlalchemy import Connection, bindparam, text

logger = logging.getLogger(__name__)

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261230_static_qa_into_architecture"
TEMPLATES = (V3, FULLSTACK)
REVIEW_STAGE = "review"
FOLDED = "static_qa"
INTO = "architecture_reviewer"
_CLOSED_STATES = ("done", "wont_do")

ROLES: dict[str, RoleRefresh] = {
    INTO: RoleRefresh(
        "agents/misc_agents/architecture_reviewer_v1.md", "## Dependencies and static policy"
    ),
    "spec": RoleRefresh("agents/2_spec/spec_v1.md", "implement onward reruns"),
}


@migration("20261230_static_qa_into_architecture", after="20261230_real_samples_and_listed_checks")
def m_static_qa_into_architecture(conn: Connection) -> None:
    if table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions"):
        for slug, row in ROLES.items():
            refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
    if not table_exists(conn, "workflow_templates"):
        return
    for slug in TEMPLATES:
        _drop_lane(conn, slug)


def _drop_lane(conn: Connection, slug: str) -> None:
    row = (
        conn.execute(
            text("SELECT id, version, stages_json FROM workflow_templates WHERE slug=:s"),
            {"s": slug},
        )
        .mappings()
        .fetchone()
    )
    if row is None:
        return
    stages = json.loads(row["stages_json"] or "[]")
    stage = next((each for each in stages if each.get("key") == REVIEW_STAGE), None)
    if stage is None:
        return
    lanes = stage.get("parallel_agents") or []
    agents = {lane.get("agent_id") for lane in lanes}
    if FOLDED not in agents:
        return
    if INTO not in agents:
        logger.warning("%s: no %s lane to take %s's checks; not changed", slug, INTO, FOLDED)
        return
    stage["parallel_agents"] = [lane for lane in lanes if lane.get("agent_id") != FOLDED]
    old = int(row["version"] or 1)
    conn.execute(
        text("UPDATE workflow_templates SET stages_json=:st, version=:v WHERE id=:id"),
        {"st": json.dumps(stages), "v": old + 1, "id": row["id"]},
    )
    snapshot_template_version(
        conn, row["id"], old + 1, "architecture review covers static QA; its lane is gone"
    )
    logger.info("%s: moved %d open tickets to v%d", slug, _move(conn, row["id"], old), old + 1)


def _move(conn: Connection, template_id: str, old: int) -> int:
    """Pin open tickets on ``old`` to the next version, statuses untouched."""
    if not (table_exists(conn, "workflow_instances") and table_exists(conn, "tickets")):
        return 0
    return conn.execute(
        text(
            "UPDATE workflow_instances SET template_version=:v WHERE template_id=:tid "
            "AND template_version=:old AND current_stage_key != :review "
            "AND ticket_id IN (SELECT id FROM tickets WHERE state NOT IN :closed)"
        ).bindparams(bindparam("closed", expanding=True)),
        {
            "v": old + 1,
            "old": old,
            "tid": template_id,
            "review": REVIEW_STAGE,
            "closed": list(_CLOSED_STATES),
        },
    ).rowcount
