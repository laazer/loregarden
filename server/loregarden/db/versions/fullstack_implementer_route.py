"""loregarden's implement stage can run `fullstack_implementer`.

A ticket needing both `server/` and `client/` work ran the two scoped
implementers in turn. Over the 30 days to 2026-12-30, 30 of 128 tickets ran
both, at 5.6 implement runs each against about 2.8 for the rest
(lg-adopt-from-3488).

The route declares one specialty, a word tickets rarely use: what selects this
agent is the branch's files (`services.stages.branch_owner`), and
`stage_offers_agent` needs a route to offer it.

Only this template: `product-tdd` serves another repository, where this has not
been measured. A version-pinned ticket keeps the snapshot it was pinned to, so
in-flight work is not moved.
"""

from __future__ import annotations

import json
import logging

from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)

TEMPLATE = "studio-loregarden-tdd-v3"
IMPLEMENT_STAGE = "implement"

ROUTE = {
    "languages": [],
    "specialties": ["fullstack"],
    "agent_id": FULLSTACK_AGENT_ID,
    "skill_name": "",
    "default": False,
    "to_stage": "",
}


@migration("20261230_fullstack_implementer_route", after="20261229_studio_prompt_history")
def m_fullstack_implementer_route(conn: Connection) -> None:
    if not table_exists(conn, "workflow_templates"):
        return
    row = (
        conn.execute(
            text("SELECT id, version, stages_json FROM workflow_templates WHERE slug=:s"),
            {"s": TEMPLATE},
        )
        .mappings()
        .fetchone()
    )
    if row is None:
        return
    stages = json.loads(row["stages_json"] or "[]")
    stage = next((each for each in stages if each.get("key") == IMPLEMENT_STAGE), None)
    if stage is None or stage.get("stage_type") != "classify":
        logger.warning("%s has no classify %s stage; not changed", TEMPLATE, IMPLEMENT_STAGE)
        return
    routes = stage.get("classify_routes") or []
    if any(route.get("agent_id") == FULLSTACK_AGENT_ID for route in routes):
        return
    # Ahead of the default, which every template keeps last.
    fallback = next((i for i, route in enumerate(routes) if route.get("default")), len(routes))
    stage["classify_routes"] = [*routes[:fallback], dict(ROUTE), *routes[fallback:]]
    new_version = int(row["version"] or 1) + 1
    conn.execute(
        text("UPDATE workflow_templates SET stages_json=:st, version=:v WHERE id=:id"),
        {"st": json.dumps(stages), "v": new_version, "id": row["id"]},
    )
    snapshot_template_version(
        conn, row["id"], new_version, "implement can run the full-stack implementer"
    )
