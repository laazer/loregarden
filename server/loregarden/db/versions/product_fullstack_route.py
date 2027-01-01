"""`product-tdd`'s implement stage can run the full-stack implementer too.

`fullstack_implementer_route` gave loregarden's own workflow this route and left
`product-tdd` out because nothing had been measured there. Measured on loremaker
over the 30 days to 2026-12-31: 10 tickets ran both scoped implementers, at 88
implement runs between them, and 8 of the 10 had files in both trees before the
first of those runs. `services.stages.branch_owner` picks this agent on exactly that,
once the stage offers it.

A ticket keeps the version it was created on, so open tickets on the version
published before this one move up. Only the added route differs, so their
statuses stay true.
"""

from __future__ import annotations

import json
import logging

from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from loregarden.db.versions.fullstack_implementer_route import IMPLEMENT_STAGE, ROUTE
from sqlalchemy import Connection, bindparam, text

logger = logging.getLogger(__name__)

TEMPLATE = "product-tdd"
_CLOSED_STATES = ("done", "wont_do")


@migration("20261231_product_fullstack_route", after="20261231_late_findings_defer")
def m_product_fullstack_route(conn: Connection) -> None:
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
    fallback = next((i for i, route in enumerate(routes) if route.get("default")), len(routes))
    stage["classify_routes"] = [*routes[:fallback], dict(ROUTE), *routes[fallback:]]
    old = int(row["version"] or 1)
    conn.execute(
        text("UPDATE workflow_templates SET stages_json=:st, version=:v WHERE id=:id"),
        {"st": json.dumps(stages), "v": old + 1, "id": row["id"]},
    )
    snapshot_template_version(
        conn, row["id"], old + 1, "implement can run the full-stack implementer"
    )
    logger.info("%s: moved %d open tickets to v%d", TEMPLATE, _move(conn, row["id"], old), old + 1)


def _move(conn: Connection, template_id: str, old: int) -> int:
    """Pin open tickets on ``old`` to the next version, statuses untouched."""
    if not (table_exists(conn, "workflow_instances") and table_exists(conn, "tickets")):
        return 0
    return conn.execute(
        text(
            "UPDATE workflow_instances SET template_version=:v "
            "WHERE template_id=:tid AND template_version=:old "
            "AND ticket_id IN (SELECT id FROM tickets WHERE state NOT IN :closed)"
        ).bindparams(bindparam("closed", expanding=True)),
        {"v": old + 1, "old": old, "tid": template_id, "closed": list(_CLOSED_STATES)},
    ).rowcount
