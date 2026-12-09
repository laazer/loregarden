"""The sprite-batch template's visual review looks at rendered images, not a web page.

`WorkflowStageDef.review_surface` (#1217) lets a stage declare that its
`visual_qa` lane reviews images the change produces. The `studio-sprite-batch`
template is the one stage that does: a sprite batch's change is a set of sprite
sheets, and its lane had no record it could honestly write
(blob-sprite-studio-226 bounced three rounds and blocked; 224's lane invented a
3999 px and a 24 px "viewport" to get past the browser rule).

Three edits, to the published template and to its Studio draft alike. A draft
left behind would put the old shape back on the next publish, which builds the
template from the draft (`publish_workflow`).

- `visual-review` declares `review_surface: rendered_asset`.
- Its brief loses the one sentence that sends the lane to the asset editor
  ("run the blobert asset editor for this worktree instead") and gains how to
  record a rendered review. The rest of the operator's brief is kept word for
  word. If that sentence is no longer there, a person has rewritten the brief in
  Studio, and the brief is left alone with a warning.
- The template version is bumped and snapshotted, as a Studio edit would be.

Instances pin their template version, so a ticket keeps the stages it started
with. A ticket not yet done that is pinned to the version this replaces, with exactly
its stage keys, moves to the new one with its stage statuses intact: between
those two versions only this field differs, so its progress is still true. That
is how 224 and 226, both blocked at this stage, get the new review. A ticket on
an older version keeps its pin, because the versions between differ in briefs
and routes the operator changed in Studio, and moving it would put those on a
ticket that never ran under them.
"""

from __future__ import annotations

import json
import logging

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from sqlalchemy import Connection, bindparam, text

logger = logging.getLogger(__name__)

MIGRATION_ID = "20261209_sprite_batch_reviews_rendered_assets"
TEMPLATE = "studio-sprite-batch"
DRAFT = "sprite-batch"
STAGE = "visual-review"
RENDERED_ASSET = "rendered_asset"
#: The operator's sentence that pointed the lane at a browser instance.
EDITOR_SENTENCE = (
    "This workspace has no loregarden/server template: run the blobert asset editor for "
    "this worktree instead."
)
RECORD_SENTENCE = (
    "Nothing is launched: record the review with surface=rendered_asset, no "
    "instance_template and no viewports, naming each sheet, loop and preview you compared "
    "and the scale you viewed it at in compared_regions."
)
_DONE_STATES = ("done", "wont_do")


@migration("20261209_sprite_batch_reviews_rendered_assets", after="20261208_symbol_map_contents")
def m_sprite_batch_reviews_rendered_assets(conn: Connection) -> None:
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
    if not row:
        return
    stages = json.loads(row["stages_json"] or "[]")
    changed = declare_rendered_review(stages)
    if changed is None:
        return
    new_version = int(row["version"] or 1) + 1
    conn.execute(
        text("UPDATE workflow_templates SET stages_json=:st, version=:v WHERE id=:id"),
        {"st": json.dumps(changed), "v": new_version, "id": row["id"]},
    )
    snapshot_template_version(
        conn, row["id"], new_version, "Visual review looks at rendered images, not a web page"
    )
    _update_draft(conn)
    moved = repin_unchanged_open_tickets(conn, row["id"], new_version - 1, changed)
    logger.info("%s: moved %d open tickets to v%d", TEMPLATE, moved, new_version)


def declare_rendered_review(stages: list[dict]) -> list[dict] | None:
    """``stages`` with the visual-review stage declaring a rendered review, or None.

    None when there is nothing to change: no such stage (a person removed it),
    or it already declares the surface (this migration ran).
    """
    target = next((stage for stage in stages if stage.get("key") == STAGE), None)
    if target is None:
        logger.warning("%s: %s has no %r stage; leaving it as it is", MIGRATION_ID, TEMPLATE, STAGE)
        return None
    if target.get("review_surface") == RENDERED_ASSET:
        return None
    updated = dict(target, review_surface=RENDERED_ASSET)
    brief = str(target.get("stage_brief") or "")
    if EDITOR_SENTENCE in brief:
        updated["stage_brief"] = brief.replace(EDITOR_SENTENCE, RECORD_SENTENCE)
    else:
        logger.warning(
            "%s: %s's %r brief no longer carries the asset-editor sentence; the brief is "
            "left as a person wrote it",
            MIGRATION_ID,
            TEMPLATE,
            STAGE,
        )
    return [updated if stage is target else stage for stage in stages]


def _update_draft(conn: Connection) -> None:
    if not table_exists(conn, "studio_workflows"):
        return
    draft = (
        conn.execute(
            text("SELECT id, stages_json FROM studio_workflows WHERE slug=:s"), {"s": DRAFT}
        )
        .mappings()
        .fetchone()
    )
    if not draft:
        return
    changed = declare_rendered_review(json.loads(draft["stages_json"] or "[]"))
    if changed is None:
        return
    conn.execute(
        text("UPDATE studio_workflows SET stages_json=:st WHERE id=:id"),
        {"st": json.dumps(changed), "id": draft["id"]},
    )


def repin_unchanged_open_tickets(
    conn: Connection, template_id: str, previous: int, stages: list[dict]
) -> int:
    """Move every open ticket pinned to ``previous``, with ``stages``'s keys, one version on.

    The stage list and its statuses are kept: only a field changed between the
    two versions, so the ticket's progress is still true of the new one.
    """
    if not table_exists(conn, "workflow_instances") or not table_exists(conn, "tickets"):
        return 0
    keys = {stage["key"] for stage in stages}
    rows = (
        conn.execute(
            text(
                "SELECT i.id, i.stages_json FROM workflow_instances i "
                "JOIN tickets t ON t.id = i.ticket_id "
                "WHERE i.template_id = :tid AND t.state NOT IN :done "
                "AND i.template_version = :prev"
            ).bindparams(bindparam("done", expanding=True)),
            {"tid": template_id, "done": list(_DONE_STATES), "prev": previous},
        )
        .mappings()
        .fetchall()
    )
    moved = 0
    for row in rows:
        pinned_keys = {entry.get("key") for entry in json.loads(row["stages_json"] or "[]")}
        if pinned_keys != keys:
            continue
        conn.execute(
            text("UPDATE workflow_instances SET template_version=:v WHERE id=:id"),
            {"v": previous + 1, "id": row["id"]},
        )
        moved += 1
    return moved
