"""loregarden's review stage dispatches `visual_qa` only when the diff touches the UI.

The `review` stage of `studio-loregarden-tdd-v3` fans out to four lenses on every
ticket. Over the 30 days to 2026-12-19, 203 of `visual_qa`'s 223 runs were on
tickets whose implement stage changed nothing under the client's pages or
components (lg-adopt-from-3448). This declares the lane's trigger set, which
`services.review_dispatch` reads; the other three lanes declare none and keep
running on every ticket.

The set is what renders: pages, components, the hive canvas, the hooks and
state they read, the global stylesheets and the app shell. Replayed against the
same 30 days, 126 of 246 `visual_qa` runs would not have been dispatched, 49
would, and 71 would have run because an earlier run on the ticket left no
changed-path record (an unknown diff dispatches).

Only this template: `product-tdd` and `blobert-tdd` review other repositories,
whose surfaces live elsewhere. A version-pinned ticket keeps the snapshot it
was pinned to, so in-flight work is not moved.
"""

from __future__ import annotations

import json
import logging

from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)

MIGRATION_ID = "20261219_visual_qa_dispatch_paths"
TEMPLATE = "studio-loregarden-tdd-v3"
REVIEW_STAGE = "review"

#: Repo-relative prefixes; see `ParallelAgentSpec.dispatch_when_paths`.
VISUAL_QA_DISPATCH_PATHS = [
    "client/src/pages",
    "client/src/components",
    "client/src/lib/hive",
    "client/src/hooks",
    "client/src/state",
    "client/src/index.css",
    "client/src/App.css",
    "client/src/App.tsx",
    "client/src/main.tsx",
    "client/index.html",
    "client/public",
]


@migration("20261219_visual_qa_dispatch_paths", after="20261219_tree_publish_claim_lease")
def m_visual_qa_dispatch_paths(conn: Connection) -> None:
    declare_lane_dispatch_paths(
        conn,
        template=TEMPLATE,
        stage_key=REVIEW_STAGE,
        lanes={VISUAL_QA_AGENT_ID: VISUAL_QA_DISPATCH_PATHS},
        migration_id=MIGRATION_ID,
        change_note="visual_qa dispatched only when the diff touches the UI",
    )


def declare_lane_dispatch_paths(
    conn: Connection,
    *,
    template: str,
    stage_key: str,
    lanes: dict[str, list[str]],
    migration_id: str,
    change_note: str,
) -> None:
    """Set `dispatch_when_paths` on the named lanes of ``template``'s parallel ``stage_key``.

    Each lane is keyed by agent id. A lane that already declares paths is left
    alone, whoever wrote them; a lane the stage lacks is reported and skipped.
    When anything changed, the template is republished as one new version with
    a snapshot.
    """
    if not table_exists(conn, "workflow_templates"):
        return
    row = (
        conn.execute(
            text("SELECT id, version, stages_json FROM workflow_templates WHERE slug=:s"),
            {"s": template},
        )
        .mappings()
        .fetchone()
    )
    if row is None:
        return

    stages = json.loads(row["stages_json"] or "[]")
    stage = next((each for each in stages if each.get("key") == stage_key), None)
    if stage is None or stage.get("stage_type") != "parallel":
        logger.warning(
            "%s: %s has no parallel %s stage; not changed", migration_id, template, stage_key
        )
        return
    members = {member.get("agent_id"): member for member in stage.get("parallel_agents") or []}
    changed = False
    for agent_id, paths in lanes.items():
        member = members.get(agent_id)
        if member is None:
            logger.warning(
                "%s: %s %s has no %s lane; not changed", migration_id, template, stage_key, agent_id
            )
            continue
        if member.get("dispatch_when_paths"):
            continue  # already declared, by this migration's first pass or by an operator
        member["dispatch_when_paths"] = list(paths)
        changed = True
    if not changed:
        return

    new_version = int(row["version"] or 1) + 1
    conn.execute(
        text("UPDATE workflow_templates SET stages_json=:st, version=:v WHERE id=:id"),
        {"st": json.dumps(stages), "v": new_version, "id": row["id"]},
    )
    snapshot_template_version(conn, row["id"], new_version, change_note)
