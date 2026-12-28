"""blobert-tdd has a bot win the game before a person is asked to playtest it.

`playtest` is a person's sign-off, and a person opened the build with nothing
saying it could still be finished. In 108 stage runs that had blobert's game
bridge connected, no agent called it once. The new `playthrough` stage runs
`playtester`, which plays one seeded run and attaches the video of the win to
the ticket, where the sign-off shows it.

A stage of its own, because `playtest` is a person's by naming no agent: its
sign-off, checklist and review kit all follow from that (`is_agentless_stage`).
A parallel stage of one lane, because only a parallel member may declare
`dispatch_when_paths` (`services.review_dispatch`): a run costs half an hour and
a game window, and a ticket that changed no file the game loads cannot change
how it plays. It is `optional`, like the `playtest` it serves.

Tickets that have started keep their stages; see `migrations_template_moves`.
"""

from __future__ import annotations

import json
import logging

from loregarden.agents.registry import PLAYTESTER_AGENT_ID
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_template_moves import move_never_run_backlog, pin_unpinned
from loregarden.db.migrations_templates import snapshot_template_version
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261228_blobert_playthrough_stage"
TEMPLATE = "blobert-tdd"
WORKSPACE = "blobert"
STAGE = "playthrough"
_GATE, _PLAYTEST, _IMPLEMENT = "ac_gate", "playtest", "implement"

#: What the game loads: every `res://` folder its scripts, scenes and project
#: file name (blobert main, 2026-12-28).
DISPATCH_PATHS = [
    "scripts",
    "scenes",
    "assets",
    "addons",
    "registry",
    "project.godot",
    "asset_generation/python/animated_exports",
    "asset_generation/python/player_exports",
    "asset_generation/python/model_registry",
]

BRIEF = """\
Play blobert's procedural run on this checkout and attach the video of the win.

- Instance: `blobert/game-bridge`, params `display=windowed`, `fixed_fps=60`, `seed=777`. The \
first launch in a fresh checkout imports the project and can take several minutes.
- Play command, from the checkout root, exactly in this shape so it needs no approval:
  `PYTHONPATH=asset_generation/python/src bash ci/scripts/asset_python.sh -m \
blobert_game_bridge_mcp.film play --seed 777 --style fight --out .godot/playthrough-777.json`
  It writes the record there and, when the run is won, `.godot/playthrough-777.mp4`. `.godot` is \
ignored by git. Exit code 2 means it could not play.
- The record is too long for Read, and an inline script stops for approval. Read it with:
  `cat .godot/playthrough-777.json | jq 'del(.samples, .moves, .transitions)'`
  and what happened in the run with:
  `cat .godot/playthrough-777.json | jq -c '.transitions[]'`
- First seed 777, which the bot wins on main. Second seed 1234, which nobody has checked: a loss \
there is weak evidence."""

STAGE_DEF = {
    "key": STAGE,
    "name": "Bot playthrough",
    "agent_id": "",
    "skill_name": "",
    "stage_type": "parallel",
    "parallel_agents": [
        {
            "agent_id": PLAYTESTER_AGENT_ID,
            "skill_name": "",
            "dispatch_when_paths": DISPATCH_PATHS,
        }
    ],
    "optional": True,
    "stage_brief": BRIEF,
    # Counted from the run's last output, which a waiting run gives every 10 minutes.
    "timeout_seconds": 2700,
    "exit_actions_enabled": False,
    "exit_actions": [],
}


@migration("20261228_blobert_playthrough_stage", after="20261226_landing_holds")
def m_blobert_playthrough_stage(conn: Connection) -> None:
    if not table_exists(conn, "workflow_templates"):
        return
    row = (
        conn.execute(
            text(
                "SELECT id, version, stages_json, transitions_json "
                "FROM workflow_templates WHERE slug=:s"
            ),
            {"s": TEMPLATE},
        )
        .mappings()
        .first()
    )
    if row is None:
        return
    stages = json.loads(row["stages_json"] or "[]")
    transitions = json.loads(row["transitions_json"] or "[]")
    keys = {stage.get("key") for stage in stages}
    if STAGE in keys:
        return
    leads_in = any((e["from"], e["to"]) == (_GATE, _PLAYTEST) for e in transitions)
    if not {_GATE, _PLAYTEST, _IMPLEMENT} <= keys or not leads_in:
        # Not silent: playtests keep opening on a build nothing has finished.
        logger.warning(
            "%s: %s no longer goes from %s to %s; leaving it as it is",
            MIGRATION_ID,
            TEMPLATE,
            _GATE,
            _PLAYTEST,
        )
        return

    new_stages = with_playthrough(stages)
    old_version = int(row["version"] or 1)
    new_version = old_version + 1
    moved = move_never_run_backlog(
        conn,
        workspace_slug=WORKSPACE,
        from_template_id=row["id"],
        to_template_id=row["id"],
        version=new_version,
        stages=new_stages,
    )
    pinned = pin_unpinned(conn, row["id"], old_version)
    conn.execute(
        text(
            "UPDATE workflow_templates SET stages_json=:st, transitions_json=:tr, version=:v "
            "WHERE id=:id"
        ),
        {
            "st": json.dumps(new_stages),
            "tr": json.dumps(through_playthrough(transitions)),
            "v": new_version,
            "id": row["id"],
        },
    )
    snapshot_template_version(
        conn, row["id"], new_version, "Bot playthrough before the playtest sign-off"
    )
    logger.info(
        "%s: moved %d never-run tickets to v%d, pinned %d unpinned to v%d",
        TEMPLATE,
        moved,
        new_version,
        pinned,
        old_version,
    )


def with_playthrough(stages: list[dict]) -> list[dict]:
    """`stages` with the playthrough just before playtest, reordered."""
    out: list[dict] = []
    for stage in sorted(stages, key=lambda s: s.get("order", 0)):
        if stage.get("key") == _PLAYTEST:
            out.append(dict(STAGE_DEF))
        out.append(stage)
    return [{**stage, "order": index} for index, stage in enumerate(out, start=1)]


def through_playthrough(transitions: list[dict]) -> list[dict]:
    """ac_gate → playtest becomes ac_gate → playthrough → playtest."""
    out = [
        {**edge, "to": STAGE} if (edge["from"], edge["to"]) == (_GATE, _PLAYTEST) else edge
        for edge in transitions
    ]
    return [
        *out,
        {"from": STAGE, "to": _PLAYTEST, "when": "pass"},
        {"from": STAGE, "to": _IMPLEMENT, "when": "reject"},
    ]
