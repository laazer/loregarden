"""`product-tdd` grows a visual review lane, and tinkercg joins loremaker on it.

Three things v1 left open, closed together because they are one republication:

1. The `review` stage gains `visual_qa` as a fourth lane, beside architecture,
   static and security. v1 omitted it deliberately — the lane's role body ran
   loregarden's own runner — and the lane now resolves its runner and instance
   from the workspace it is reviewing (`services.visual_qa_result`), so there is
   nothing loregarden-specific left to omit.
2. The `implement` brief stops naming loregarden's runner. The stored row is
   what the orchestrator hands an agent, so rewriting the literal in
   `product_tdd_template` reaches only a database that has never run it; this
   rewrites the row every live workspace dispatches from.
3. tinkercg moves onto the template, which v1 could not: it hardcoded
   loremaker.

**In-flight tickets do not move, and that is the property worth the care.** The
template-service call that re-points a workspace gives every ticket on the old
template a fresh all-pending stage list, started or not — it would rewind work
in flight while reporting both workspaces moved. So: `pin_unpinned` first, which
freezes everything already following the live row at the version it was written
against, then `move_never_run_backlog`, which moves only a backlog ticket no
agent and no orchestration has ever run. A started ticket keeps its template pin
and its stage key byte for byte.
"""

from __future__ import annotations

import json
import logging

from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_template_moves import move_never_run_backlog, pin_unpinned
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from loregarden.db.versions.product_tdd_template import IMPLEMENT_BRIEF
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261203_product_tdd_visual_lane"
TEMPLATE = "product-tdd"
REVIEW_STAGE = "review"
IMPLEMENT_STAGE = "implement"

#: AC4 names these two and only these two. lore-eden and blobert share
#: `loregarden-tdd` and are not moved.
WORKSPACES = ("tinkercg", "loremaker")

#: The lane as it is stored: an `agent_id` and nothing else. A footprint is
#: declarable per lane (`ParallelAgentSpec.docker_footprint`), and this lane
#: declares none, because neither product workspace has committed an instance
#: template or a runner yet — the lane's first dispatch there reports
#: `not_captured` without starting a browser, and a grant held against that is
#: capacity taken from the stages that do start one.
LANE = {"agent_id": VISUAL_QA_AGENT_ID}


@migration("20261203_product_tdd_visual_lane", after="20261202_planner_expands_initiative")
def m_product_tdd_visual_lane(conn: Connection) -> None:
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
    by_key = {stage.get("key"): stage for stage in stages}
    review = by_key.get(REVIEW_STAGE)
    if review is None or review.get("stage_type") != "parallel":
        logger.warning("%s: %s has no parallel review stage; not reshaped", MIGRATION_ID, TEMPLATE)
        return
    lanes = review.get("parallel_agents") or []
    if any(lane.get("agent_id") == VISUAL_QA_AGENT_ID for lane in lanes):
        return  # already republished; the suite applies every migration twice

    template_id, version = row["id"], int(row["version"] or 1)
    # Before the edit, so what is pinned here is the row as it stands.
    pin_unpinned(conn, template_id, version)

    review["parallel_agents"] = [*lanes, dict(LANE)]
    implement = by_key.get(IMPLEMENT_STAGE)
    if implement is not None:
        implement["stage_brief"] = IMPLEMENT_BRIEF

    new_version = version + 1
    conn.execute(
        text("UPDATE workflow_templates SET stages_json=:st, version=:v WHERE id=:id"),
        {"st": json.dumps(stages), "v": new_version, "id": template_id},
    )
    snapshot_template_version(
        conn, template_id, new_version, "Visual review lane, and a workspace-neutral brief"
    )
    for slug in WORKSPACES:
        _move_workspace(conn, slug, template_id=template_id, version=new_version, stages=stages)


def _move_workspace(
    conn: Connection, slug: str, *, template_id: str, version: int, stages: list[dict]
) -> None:
    """Point `slug` at the republished template, and re-pin its never-run backlog.

    A workspace already on `product-tdd` (loremaker) is the `from == to` case:
    the row needs no change and its backlog still needs moving off the version
    with no lane in it, which `move_never_run_backlog` does because it filters
    on template id and is blind to the version.
    """
    if not table_exists(conn, "workspaces"):
        return
    previous_id = conn.execute(
        text("SELECT workflow_template_id FROM workspaces WHERE slug=:ws"), {"ws": slug}
    ).scalar()
    if not previous_id:
        # No such workspace in this database (a fresh checkout, CI), or a person
        # has detached it from every template. Either way, nothing to move.
        logger.info("%s: %s is on no template here; not moved", MIGRATION_ID, slug)
        return
    if previous_id != template_id:
        conn.execute(
            text("UPDATE workspaces SET workflow_template_id=:new WHERE slug=:ws"),
            {"new": template_id, "ws": slug},
        )
    moved = move_never_run_backlog(
        conn,
        workspace_slug=slug,
        from_template_id=previous_id,
        to_template_id=template_id,
        version=version,
        stages=stages,
    )
    logger.info("%s: moved %d never-run %s tickets onto %s", MIGRATION_ID, moved, slug, TEMPLATE)
