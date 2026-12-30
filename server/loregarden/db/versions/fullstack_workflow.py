"""A workflow whose implement stage is the full-stack implementer, and v3's open tickets moved up.

`studio-loregarden-fullstack-tdd` is `studio-loregarden-tdd-v3` as it stands,
except that implement always runs `fullstack_implementer`. On v3 that agent runs
only once the branch has files in both trees; a ticket known from the start to
need both can be put on this one (`loregarden_set_ticket_workflow`). It is copied
from the live row, not spelled out, so it starts with every edit made in Studio.

It is not offered to a ticket automatically: which tickets need both trees is a
judgement about their text, which a migration should not make.

The second half is for v3 itself. A ticket keeps the template version it was
created on, so publishing the full-stack route (`fullstack_implementer_route`)
reached none of the roughly 1,500 open tickets already pinned. Between v21, v22
and the published version the stage keys and transitions are the same, and only
review-lane paths and this route differ, so an open ticket's progress stays true
and it moves with its statuses intact. Older versions have other stages and
keep their pin.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from uuid import uuid4

from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from loregarden.db.versions.fullstack_implementer_route import IMPLEMENT_STAGE
from loregarden.db.versions.fullstack_implementer_route import TEMPLATE as SOURCE
from sqlalchemy import Connection, bindparam, text

logger = logging.getLogger(__name__)

TEMPLATE = "studio-loregarden-fullstack-tdd"
#: The versions of `SOURCE` whose stages differ from the published one only in
#: fields a started ticket can take up midway.
SAME_SHAPE_VERSIONS = (21, 22)
_CLOSED_STATES = ("done", "wont_do")

#: The refactor lane keeps its method; everything else is the default.
ROUTES = [
    {
        "languages": [],
        "specialties": ["refactor"],
        "agent_id": FULLSTACK_AGENT_ID,
        "skill_name": "refactor",
        "default": False,
        "to_stage": "",
    },
    {
        "languages": [],
        "specialties": ["fullstack"],
        "agent_id": FULLSTACK_AGENT_ID,
        "skill_name": "",
        "default": True,
        "to_stage": "",
    },
]


@migration("20261230_fullstack_workflow", after="20261230_fullstack_implementer_route")
def m_fullstack_workflow(conn: Connection) -> None:
    if not table_exists(conn, "workflow_templates"):
        return
    source = (
        conn.execute(
            text(
                "SELECT id, version, stages_json, transitions_json, gate_commands_json "
                "FROM workflow_templates WHERE slug=:s"
            ),
            {"s": SOURCE},
        )
        .mappings()
        .fetchone()
    )
    if source is None:
        return
    _publish(conn, dict(source))
    moved = _move_open_tickets(conn, source["id"], int(source["version"] or 1))
    logger.info("%s: moved %d open tickets to v%s", SOURCE, moved, source["version"])


def _publish(conn: Connection, source: dict) -> None:
    if conn.execute(
        text("SELECT 1 FROM workflow_templates WHERE slug=:s"), {"s": TEMPLATE}
    ).first():
        return
    stages = json.loads(source["stages_json"] or "[]")
    stage = next((each for each in stages if each.get("key") == IMPLEMENT_STAGE), None)
    if stage is None or stage.get("stage_type") != "classify":
        logger.warning("%s has no classify %s stage; no %s", SOURCE, IMPLEMENT_STAGE, TEMPLATE)
        return
    stage["agent_id"] = FULLSTACK_AGENT_ID
    stage["classify_routes"] = ROUTES
    template_id = str(uuid4())
    conn.execute(
        text(
            "INSERT INTO workflow_templates (id, slug, name, description, stages_json, "
            "transitions_json, gate_commands_json, source_path, version, built_in, created_at) "
            "VALUES (:id, :slug, 'Loregarden Full-stack TDD', :description, :stages, "
            ":transitions, :gates, :source, 1, 1, :now)"
        ),
        {
            "id": template_id,
            "slug": TEMPLATE,
            "description": (
                "Loregarden TDD V3 for a ticket that needs both server and client work: one "
                "full-stack implementer builds both halves."
            ),
            "stages": json.dumps(stages),
            "transitions": source["transitions_json"],
            "gates": source["gate_commands_json"],
            "source": "migration:20261230_fullstack_workflow",
            "now": datetime.now(timezone.utc),
        },
    )
    snapshot_template_version(conn, template_id, 1, f"Copied from {SOURCE} v{source['version']}")


def _move_open_tickets(conn: Connection, template_id: str, version: int) -> int:
    """Pin open tickets on a same-shaped version to ``version``, statuses untouched."""
    if not (table_exists(conn, "workflow_instances") and table_exists(conn, "tickets")):
        return 0
    return conn.execute(
        text(
            "UPDATE workflow_instances SET template_version=:v "
            "WHERE template_id=:tid AND template_version IN :same AND template_version < :v "
            "AND ticket_id IN (SELECT id FROM tickets WHERE state NOT IN :closed)"
        ).bindparams(bindparam("same", expanding=True), bindparam("closed", expanding=True)),
        {
            "v": version,
            "tid": template_id,
            "same": list(SAME_SHAPE_VERSIONS),
            "closed": list(_CLOSED_STATES),
        },
    ).rowcount
