"""Bring the live `absorb-adapt` and `vulcan` rows back in step with their files.

`seed_builtin_skills` inserts a missing slug and never updates one, so a
`SKILL.md` edit reaches no database that already holds the skill. Both rows were
behind their files when `fix-churn` landed (2026-12-17): `absorb-adapt` by three
edits (the re-entered-invariant signal, two classification rows, the threshold
placeholder) and `vulcan` by the hand-off to `fix-churn`. That change made both
skills hand off to it, and a hand-off only in the file never reaches the chat
composer's `/` menu, which renders the row.

`absorb-adapt` was skipped by `20261126_thresholds_in_skill_bodies` because its
history holds a version authored `lg-milestone-that-718`, which that migration's
guard reads as a person's edit. It was an agent run, and its change (the
Obsidian-checkpoint paragraph) is in the file word for word, so replacing the
body loses none of it. The operator asked for this resync on 2026-12-17. Any
OTHER non-machine author still means a person owns the row, and it is left
alone with a warning, as every skill migration here does.

The body is read from the file at migration time, the way the seed reads it,
so the row equals what `parse_skill_markdown` makes of the file. Each change is
a new skill version, as an edit through the UI would be.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from uuid import uuid4

from loregarden.db.migration_utils import table_exists
from loregarden.db.prompt_file_step import PromptTable, last_matched_its_file
from loregarden.db.versions import migration
from loregarden.services.skill_service import parse_skill_markdown, skill_seed_root
from loregarden.services.thresholds.documents import MACHINE_AUTHORS
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)

RESYNCED_SKILLS = ("absorb-adapt", "vulcan")

#: Non-machine authors whose edit is known to be in the file already, so a
#: resync does not overwrite anything they wrote. Named one by one: a new
#: author here is a claim a reviewer checks against that author's snapshot.
_AUTHORS_IN_THE_FILE = frozenset({"lg-milestone-that-718"})

_SNAPSHOT_FIELDS = (
    "slug",
    "name",
    "description",
    "body",
    "required_capabilities_json",
    "pack_id",
    "pack_commit",
    "upstream_name",
    "built_in",
)


@migration("20261217_resync_method_skills", after="20261217_tool_call_caller")
def m_resync_method_skills(conn: Connection) -> None:
    if not table_exists(conn, "skills") or not table_exists(conn, "skill_versions"):
        logger.warning("no skills tables; absorb-adapt and vulcan were not resynced")
        return
    for slug in RESYNCED_SKILLS:
        resync_skill(conn, slug, "Resynced to agent_context/skills (fix-churn hand-off)")


def skill_editors(conn: Connection, skill_id: str) -> list[str]:
    """The people whose edits stop a resync of this skill; empty when a resync may write it.

    As for a role, an edit stops counting once the body has matched its file again.
    """
    if last_matched_its_file(conn, PromptTable.SKILLS, skill_id):
        return []
    rows = conn.execute(
        text("SELECT DISTINCT created_by FROM skill_versions WHERE skill_id = :id"),
        {"id": skill_id},
    ).fetchall()
    allowed = set(MACHINE_AUTHORS) | _AUTHORS_IN_THE_FILE
    return sorted(row[0] for row in rows if row[0] not in allowed)


def resync_skill(
    conn: Connection, slug: str, note: str, *, superseded_bodies: frozenset[str] = frozenset()
) -> None:
    """Make one skill's live row equal its file; later skill edits reuse this.

    `superseded_bodies` is the sha256 set of person-edited bodies whose edits the
    migration's author checked the file already carries, as in `RoleRefresh`. Any
    other body a person edited is left alone.
    """
    path = skill_seed_root() / slug / "SKILL.md"
    try:
        parsed = parse_skill_markdown(slug, path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("skill %r was not resynced: %s unreadable: %s", slug, path, exc)
        return
    row = (
        conn.execute(
            text(
                f"SELECT id, version, {', '.join(_SNAPSHOT_FIELDS)} FROM skills WHERE slug = :slug"
            ),
            {"slug": slug},
        )
        .mappings()
        .fetchone()
    )
    if row is None:
        return  # Not seeded yet: the seed inserts it from the same file.
    if (row["body"], row["name"], row["description"]) == (
        parsed.body,
        parsed.name,
        parsed.description,
    ):
        return
    if not row["built_in"]:
        logger.warning("skill %r is operator-owned (built_in = 0); left as written", slug)
        return
    owners = skill_editors(conn, row["id"])
    body_hash = hashlib.sha256(row["body"].encode("utf-8")).hexdigest()
    if owners and body_hash not in superseded_bodies:
        logger.warning("skill %r carries edits by %s; left as written", slug, ", ".join(owners))
        return
    version = row["version"] + 1
    now = datetime.now(timezone.utc)
    conn.execute(
        text(
            "UPDATE skills SET body = :body, name = :name, description = :description, "
            "version = :version, updated_at = :now WHERE id = :id"
        ),
        {
            "body": parsed.body,
            "name": parsed.name,
            "description": parsed.description,
            "version": version,
            "now": now,
            "id": row["id"],
        },
    )
    snapshot = {field: row[field] for field in _SNAPSHOT_FIELDS} | {
        "body": parsed.body,
        "name": parsed.name,
        "description": parsed.description,
        "built_in": True,
    }
    conn.execute(
        text(
            "INSERT INTO skill_versions "
            "(id, skill_id, version, snapshot_json, created_by, change_note, created_at) "
            "VALUES (:id, :skill_id, :version, :snapshot, 'migration', :note, :now)"
        ),
        {
            "id": str(uuid4()),
            "skill_id": row["id"],
            "version": version,
            "snapshot": json.dumps(snapshot),
            "note": note,
            "now": now,
        },
    )
