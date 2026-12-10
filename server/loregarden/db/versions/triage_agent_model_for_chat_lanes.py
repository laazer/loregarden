"""The triage agent carries no model pin: its only lanes are one-shot chat lanes.

`20261009_sonnet_for_mechanical_lanes` pinned the agents it judged narrow and
mechanical, and the registry has seeded `triage` with `haiku` for longer than
that. Neither pin ever applied: `build_triage_invocation` — the one-shot path
behind every lane the `triage` agent has — asked the resolver for the workspace
tier and nothing else, so an agent `default_model` reached stage runs only. No
workflow template stage declares `triage` (checked across all eleven), and all
412 of its recorded runs have `model` NULL.

lg-milestone-that-1428 arms the agent tier on that path, because an agent's
`default_model` is a claim about every lane that runs that agent — a pin meant
for one lane belongs on that lane's stage, which is where the v3 triage pin
already lives. Honouring the pin rather than forbidding it is this ticket's
settled direction: `resolve_model_for_adapter` already ranks
`env > ticket > stage > agent > workspace > settings` and already takes
`agent_model`, so the defect was one caller asking a shorter question than every
other caller, not a missing mechanism. A `honors_agent_model` opt-out was
rejected: it is a second mechanism for a question tier placement already
answers, and it would leave this pin meaning nothing.

Arming the tier therefore makes this pin real for the first time, and what it
would newly reach is Baxter's home chat, branch triage, the chat corrector,
`reference_survey` area_suggest and `oversized_ticket_split` — lanes whose whole
job is driving `loregarden_*` MCP tools, on the model this repo's own
`cli_settings.WEAK_MCP_CLAUDE_MODELS` names as too weak to drive them.

So it is cleared rather than raised. Clearing preserves today's effective
behaviour exactly; raising it to sonnet would change home chat's model on no
measurement at all. A pin that is only safe because it is ignored is not a pin.
Whoever wants Baxter on a cheaper model files that with its own measurement.

The registry seed is cleared in the same change (`agents/registry.py`): `main`'s
lifespan migrates before it seeds, so clearing only the row would leave every
fresh install re-pinned after this had already run.
"""

from __future__ import annotations

from datetime import datetime, timezone

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import snapshot_agent_version
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

#: The literal is repeated in the decorator below on purpose.
#: `shared_database_guard` reads declared ids out of the SOURCE
#: (`migration_ids.ids_declared_in_source`), so a decorator naming a constant is
#: a migration the guard cannot see — and a migration the guard cannot see is one
#: it can never refuse. `test_the_guard_reads_every_id_the_registry_holds` fails
#: on exactly that.
MIGRATION_ID = "20261112_triage_agent_model_for_chat_lanes"

#: Agents whose only lanes are one-shot chat lanes, so a `default_model` on one
#: of them cannot have been aimed at a stage.
CHAT_ONLY_AGENTS = ("triage",)


@migration("20261112_triage_agent_model_for_chat_lanes", after="20261112_research_schedule")
def m_triage_agent_model_for_chat_lanes(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    for slug in CHAT_ONLY_AGENTS:
        _clear_agent_model(conn, slug)


def _clear_agent_model(conn: Connection, slug: str) -> None:
    """Drop `slug`'s pin, snapshotting a version so the change is readable.

    Idempotent and guarded both ways: a row that is already unpinned is left
    alone, so a second pass writes nothing and does not bump a version.
    """
    row = (
        conn.execute(
            text("SELECT id, version, default_model FROM studio_agents WHERE slug=:s"),
            {"s": slug},
        )
        .mappings()
        .fetchone()
    )
    if row is None or not row["default_model"]:
        return
    now = datetime.now(timezone.utc)
    version = int(row["version"] or 1) + 1
    conn.execute(
        text("UPDATE studio_agents SET default_model='', version=:v, updated_at=:now WHERE id=:id"),
        {"v": version, "now": now, "id": row["id"]},
    )
    snapshot_agent_version(
        conn,
        agent_id=row["id"],
        version=version,
        note=(
            f"{MIGRATION_ID}: cleared default model {row['default_model']!r} — "
            f"{slug}'s lanes are all one-shot chat lanes that drive loregarden_* MCP tools"
        ),
        now=now,
    )
