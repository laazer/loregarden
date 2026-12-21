"""The roles that write tests carry "Tests that survive CI".

Agent-written tests kept passing their own stage and failing CI: a tree walk
that parsed every file (8.65 s), a gate that imported the domain model at
startup, a test that counted parent directories to find the repo root, a
`time.sleep`. At least 37 merge-queue entries failed CI that way in the two
weeks to 2026-12-19, and no live role said any of it. The stage-end gate
(`.lefthook/scripts/stage_test_budget.py`) enforces what it can; this tells the
agents first.

In place, not refreshed from the seed: `test_designer` and `test_breaker` carry
a person's Studio edits, which `refresh_role_from_seed` rightly refuses to
overwrite. Inserting one new section, before `## Stage outcome (required)` or at
the end when a body has none, undoes nothing a person wrote. A body that already
carries the heading is left alone.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import snapshot_agent_version
from loregarden.db.versions import migration
from loregarden.models.domain.enums import utcnow
from sqlalchemy import Connection, text

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261219_tests_that_survive_ci_in_roles"

#: The roles that write tests. The verifier runs tests and writes none.
SLUGS = ("test_designer", "test_breaker", "backend_implementer")

HEADING = "## Tests that survive CI"

#: Verbatim in each slug's seed file too (`test_tests_that_survive_ci_migration.py`).
SECTION = f"""{HEADING}

A test that passes your run and fails CI blocks the landing. The stage-end gate
refuses a stage that breaks these:

- Keep each test well under 1 s. CI's per-test ceiling is
  {{{{lg:threshold:SLOW_TEST_CEILING_SECONDS}}}} s times the runner's load factor, so a
  test near it fails on a loaded runner. Leaving this stage, any changed test over
  {{{{lg:threshold:STAGE_TEST_BUDGET_SECONDS}}}} s of setup plus call is refused, with no load factor.
- A test that scans the whole tree reads each file's text and skips the files
  that cannot match before parsing any; never `ast.parse` every file. Read the
  tree once, in a module-scoped fixture.
- Find the repository root with `tests.repo_paths.REPO_ROOT`, never
  `Path(__file__).parents[N]`
  (`tests/test_repo_paths.py::test_no_test_finds_the_repo_root_by_depth`).
- No `time.sleep` or other real-time wait: use a barrier or an event, or inject
  a clock (`tests/test_suite_clock_hermeticity.py::test_no_unreviewed_real_time_wait`).
- A gate script imports only lightweight modules, never the domain model
  (`loregarden.models`): every call pays that import.
"""

#: The section goes before this heading when a body has it, else at the end.
BEFORE = "## Stage outcome (required)"


def with_section(body: str) -> str:
    """`body` with `SECTION` inserted; unchanged when it already has the heading."""
    if HEADING in body:
        return body
    if BEFORE in body:
        head, tail = body.split(BEFORE, 1)
        return f"{head.rstrip()}\n\n{SECTION}\n{BEFORE}{tail}"
    return f"{body.rstrip()}\n\n{SECTION}"


@migration("20261219_tests_that_survive_ci_in_roles", after="20261218_ticket_plans")
def m_tests_that_survive_ci_in_roles(conn: Connection) -> None:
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
            note=f"{MIGRATION_ID}: {HEADING[3:]!r} section added",
            now=now,
        )
