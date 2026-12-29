"""Refresh a built-in agent's role body from its seed file, when nobody edited it.

Role bodies are DB-authoritative, so editing `agent_context/agents/**` changes
nothing for an existing install until a migration copies the new text in. This
is the copy, with the guards 0123 and 0137 each wrote by hand:

- **Marker-gated.** Only a body missing `marker` is touched, so a row already
  carrying the change — or a later rewrite of it — is left alone.
- **Person-gated.** A row any person has edited (a version written by someone
  other than `AUTOMATED_EDITORS`) is not overwritten; it is reported, because
  the stage will run without the change until someone merges it by hand.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import NamedTuple
from uuid import uuid4

from loregarden.config import settings
from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_block_kind_prompts import AUTOMATED_EDITORS
from loregarden.db.prompt_file_step import PromptTable, last_matched_its_file
from sqlalchemy import text
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)


class RoleRefresh(NamedTuple):
    """What one migration refreshes for one slug, and from where.

    The fields are exactly `refresh_role_from_seed`'s own keywords beyond the
    two a row must not carry: `slug` is the key of the `ROLES` dict a row lives
    in, and `migration_id` is the migration module's own constant. So a caller
    passes a row straight through — `refresh_role_from_seed(conn,
    migration_id=MIGRATION_ID, slug=slug, **row._asdict())` — and
    `tests/test_role_refresh_row.py` reads the keywords off the signature to
    hold the two together.

    `superseded_bodies` is the sha256 set of person-edited bodies whose edits
    the migration's author checked the seed already carries; empty means "do
    not overwrite a person's edit", which is what almost every row wants.
    """

    role_file: str
    marker: str
    superseded_bodies: frozenset[str] = frozenset()


def role_editors(conn: Connection, agent_id: str) -> set[str]:
    """The people whose edits stop a refresh of this role; empty when a refresh may write it.

    An edit stops counting once the body has matched its file again: nothing of it is
    left to lose.
    """
    if last_matched_its_file(conn, PromptTable.AGENTS, agent_id):
        return set()
    rows = conn.execute(
        text("SELECT created_by FROM studio_agent_versions WHERE agent_id=:id"), {"id": agent_id}
    ).fetchall()
    return {entry[0] for entry in rows} - AUTOMATED_EDITORS


def refresh_role_from_seed(
    conn: Connection,
    *,
    migration_id: str,
    slug: str,
    role_file: str,
    marker: str,
    superseded_bodies: frozenset[str] = frozenset(),
) -> bool:
    """Copy `role_file` into `slug`'s role body; return whether it wrote.

    A database with no agent tables yet has nothing to refresh. A body a person
    edited is left alone, unless its sha256 is in `superseded_bodies`: a body
    the migration's author compared with the seed and found the seed already
    carries every edit of.
    """
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return False
    row = (
        conn.execute(
            text("SELECT id, version, role_body FROM studio_agents WHERE slug=:s"), {"s": slug}
        )
        .mappings()
        .fetchone()
    )
    if row is None or marker in (row["role_body"] or ""):
        return False
    editors = role_editors(conn, row["id"])
    body_hash = hashlib.sha256((row["role_body"] or "").encode("utf-8")).hexdigest()
    if editors and body_hash not in superseded_bodies:
        logger.warning(
            "%s: %r was edited by %s and lacks %r — leaving it alone; merge the seed "
            "file's new section into it by hand in Studio.",
            migration_id,
            slug,
            ", ".join(sorted(editors)),
            marker,
        )
        return False
    path = settings.seed_context_dir / role_file
    if not path.is_file():
        logger.warning("%s: %s is missing; cannot refresh %r", migration_id, path, slug)
        return False
    role_body = path.read_text(encoding="utf-8")
    if marker not in role_body:
        logger.warning("%s: seed for %r lacks %r too; not refreshing", migration_id, slug, marker)
        return False

    now = datetime.now(timezone.utc)
    new_version = int(row["version"] or 1) + 1
    conn.execute(
        text("UPDATE studio_agents SET role_body=:body, version=:v, updated_at=:now WHERE id=:id"),
        {"body": role_body, "v": new_version, "now": now, "id": row["id"]},
    )
    snapshot_agent_version(
        conn,
        agent_id=row["id"],
        version=new_version,
        note=f"{migration_id}: role body refreshed from seed ({marker})",
        now=now,
    )
    logger.info("%s: refreshed %r from %s", migration_id, slug, path)
    return True


def snapshot_agent_version(
    conn: Connection, *, agent_id: str, version: int, note: str, now: datetime
) -> None:
    """Record the agent row as it now stands as `version`, authored by a migration."""
    snapshot = (
        conn.execute(
            text(
                "SELECT slug, name, description, role_body, default_model, timeout, default_skill, "
                "mcp_enabled, mcp_tools_json, gate_checks_json, handoff_checks_json, "
                "tool_grants_json, built_in FROM studio_agents WHERE id=:id"
            ),
            {"id": agent_id},
        )
        .mappings()
        .fetchone()
    )
    conn.execute(
        text(
            "INSERT INTO studio_agent_versions "
            "(id, agent_id, version, snapshot_json, created_by, change_note, created_at) "
            "VALUES (:id, :agent_id, :v, :snapshot, 'migration', :note, :now)"
        ),
        {
            "id": str(uuid4()),
            "agent_id": agent_id,
            "v": version,
            "snapshot": json.dumps(dict(snapshot)),
            "note": note,
            "now": now,
        },
    )
