"""`gatekeeper`, `triage` and `repair` get the text their seeds gained while a person's edit froze them.

Each carries a `studio-ui` edit, and `refresh_role_from_seed` leaves a
person-edited body alone, so every later seed change skipped them. Compared line
by line on 2026-12-19, each live body is older text its seed fully covers:

- `gatekeeper`: one paragraph in a shorter, older wording; the seed says the
  same and adds the measured suite times and "Budget the whole run".
- `triage`: no frontmatter and no `## Blocks have a kind` (#383). That section
  now names the `tickets` kind too, which the stage-report contract has since
  gained, so the restored text matches the contract.
- `repair`: tells the agent to `touch server/.self-improve-restart`, which the
  seed replaced with `./scripts/reload-backend.sh`.

So each is refreshed from its seed, overwriting only the exact body compared
(`superseded_bodies`, by sha256). A body edited since is reported and left alone.
"""

from __future__ import annotations

from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261219_edited_roles_restored"

#: slug -> seed file, text only the seed carries, the live body compared against it.
ROLES: dict[str, RoleRefresh] = {
    "gatekeeper": RoleRefresh(
        "agents/15_gatekeeper_review/gatekeeper_review_v1.md",
        "Budget the whole run, not just the command",
        frozenset({"c6e6fb1ec2ecf613d9dfecd6dd642784c12c3b0fe7998d1a89effc031f90b2ce"}),
    ),
    "triage": RoleRefresh(
        "agents/misc_agents/baxter_v1.md",
        "`tickets` (it waits on other tickets, named in `waiting_on`)",
        frozenset({"584ec9398f4cbe338bda85db5a6a3f34675f1b80519ec895f0ba7708bd8026b2"}),
    ),
    "repair": RoleRefresh(
        "agents/misc_agents/repair_v1.md",
        "`./scripts/reload-backend.sh` (exit 1 prints why a reload was refused)",
        frozenset({"33ba1ca13db669a0c7d4e828257de294c9b5e739c0931ab509447ffb7c4e21a9"}),
    ),
}


@migration("20261219_edited_roles_restored", after="20261219_stage_outcome_restored")
def m_edited_roles_restored(conn: Connection) -> None:
    for slug, row in ROLES.items():
        refresh_role_from_seed(conn, migration_id=MIGRATION_ID, slug=slug, **row._asdict())
