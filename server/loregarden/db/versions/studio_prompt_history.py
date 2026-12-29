"""Saved agent versions get back the prompt they were written without.

`snapshot_agent_version` left `role_body` out, so every version a role refresh
wrote had no prompt in it, and restoring one erased the agent's instructions
(119 versions on 2026-12-29, ten of them the current one).

What each held is known in two cases, and only those are filled in:

- the current version: the row itself;
- one followed directly by a `reconcile` version, which saves the whole row and
  changes only the tool list.

Any other is left as it is, and `restore_agent_version` refuses it.

Also adds the column that says whether a prompt last matched its file; see
`db.prompt_file_step`, which fills it in at startup.
"""

from __future__ import annotations

import json
import logging

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.prompt_file_step import HASH_COLUMN, PromptTable
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)


@migration("20261229_studio_prompt_history", after="20261229_resync_edited_skills")
def m_studio_prompt_history(conn: Connection) -> None:
    for prompts in PromptTable:
        add_columns_if_missing(
            conn,
            prompts.table,
            {HASH_COLUMN: f"ALTER TABLE {prompts.table} ADD COLUMN {HASH_COLUMN} VARCHAR"},
        )
    if not (table_exists(conn, "studio_agents") and table_exists(conn, "studio_agent_versions")):
        return
    unknown = []
    for agent_id, slug, version, body in conn.execute(
        text("SELECT id, slug, version, role_body FROM studio_agents")
    ).fetchall():
        unknown += [f"{slug} v{v}" for v in _fill_agent(conn, agent_id, version, body)]
    if unknown:
        logger.warning(
            "the prompt of %d saved agent version(s) is not recoverable, so they cannot be "
            "restored: %s",
            len(unknown),
            ", ".join(unknown),
        )


def _fill_agent(conn: Connection, agent_id: str, current: int, live_body: str) -> list[int]:
    """Fill in what is known of one agent's versions; return the versions that are not."""
    rows = conn.execute(
        text(
            "SELECT id, version, created_by, snapshot_json FROM studio_agent_versions "
            "WHERE agent_id = :id ORDER BY version DESC"
        ),
        {"id": agent_id},
    ).fetchall()
    unknown: list[int] = []
    #: What the version before the one just read must have held, when that is known.
    carried: tuple[int, str] | None = None
    for row_id, version, created_by, raw in rows:
        snapshot = json.loads(raw or "{}")
        if "role_body" not in snapshot:
            if version == current:
                snapshot["role_body"] = live_body
            elif carried and carried[0] == version:
                snapshot["role_body"] = carried[1]
            else:
                unknown.append(version)
                carried = None
                continue
            conn.execute(
                text("UPDATE studio_agent_versions SET snapshot_json = :snap WHERE id = :id"),
                {"snap": json.dumps(snapshot), "id": row_id},
            )
        carried = (version - 1, snapshot["role_body"]) if created_by == "reconcile" else None
    return unknown
