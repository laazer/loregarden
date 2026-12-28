"""`test_designer`, `test_breaker` and `ticket_scoper` get back `## Stage outcome (required)`.

Every other built-in role whose seed carries this section has it live, and so do
these three seeds. The live rows never got it: `migrations_block_kind_prompts`
wrote the section into the roles, and it leaves a person-edited body alone. All
three carry a `studio-ui` edit (version 2), so their stages ran with only the
injected stage-report contract to say how a run must end, and what a `blocked`
report must carry.

In place, like `tests_that_survive_ci_in_roles`, which this follows: the section
is appended at the end, where all three seeds put it (after "Tests that survive
CI" in the two test roles). That adds a section and changes nothing a person
wrote. A body that already has the heading is left alone.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import snapshot_agent_version
from loregarden.db.versions import migration
from loregarden.models.domain.enums import utcnow
from sqlalchemy import Connection, text

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261219_stage_outcome_restored"

SLUGS = ("test_designer", "test_breaker", "ticket_scoper")

HEADING = "## Stage outcome (required)"

#: The seeds' section, verbatim (`test_stage_outcome_restored_migration.py`).
SECTION = """## Stage outcome (required)

End every stage run with the `<<<LOREGARDEN_STAGE_REPORT>>>` … `<<<END_STAGE_REPORT>>>`
block (`pass` | `fail` | `needs_rework` | `blocked`). That sentinel is the routing signal —
a clean CLI exit without it **blocks** the stage. Do **not** call `loregarden_complete_stage`
from a stage run (orchestrator/autopilot only). Attach long reports via
`loregarden_attach_artifact`.
A `blocked` report **must carry `blocked_kind`** — `harness` | `work` | `decision` | `human_action` | `tickets` — a `decision` must carry 2–4 `options` a person can pick in one click, and `tickets` must carry `waiting_on`, the ids of the tickets this one waits for; a block with no kind is treated as `work` and the history says you did not say.
"""


def with_section(body: str) -> str:
    """`body` with `SECTION` appended; unchanged when it already has the heading."""
    if HEADING in body:
        return body
    return f"{body.rstrip()}\n\n{SECTION}"


@migration("20261219_stage_outcome_restored", after="20261219_tests_that_survive_ci_in_roles")
def m_stage_outcome_restored(conn: Connection) -> None:
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    now = utcnow()
    for slug in SLUGS:
        row = (
            conn.execute(
                text("SELECT id, version, role_body FROM studio_agents WHERE slug=:s"),
                {"s": slug},
            )
            .mappings()
            .fetchone()
        )
        if row is None or HEADING in (row["role_body"] or ""):
            continue
        version = int(row["version"] or 1) + 1
        conn.execute(
            text(
                "UPDATE studio_agents SET role_body=:body, version=:v, updated_at=:now WHERE id=:id"
            ),
            {
                "body": with_section(row["role_body"] or ""),
                "v": version,
                "now": now,
                "id": row["id"],
            },
        )
        snapshot_agent_version(
            conn,
            agent_id=row["id"],
            version=version,
            note=f"{MIGRATION_ID}: {HEADING[3:]!r} section restored",
            now=now,
        )
