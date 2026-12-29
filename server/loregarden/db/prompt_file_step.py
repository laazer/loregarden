"""Whether a live prompt last matched the file it came from.

A refresh must not overwrite what a person wrote. "Did a person ever edit this
row?" is the wrong test for that: seven built-in agents were edited in Studio in
July and August 2026, their edits went into the files, the rows matched the files
again, and every later refresh still skipped them.

So each row keeps the sha256 of its body as of the last time it equalled its file.
While the body still hashes to that, nothing in it is a person's alone, however the
file has moved on since. Any edit changes the hash and the row is theirs again.

Recorded at startup, after migrations and seeding, and on every Studio save.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from enum import Enum

from loregarden.agents.registry import AGENTS
from loregarden.config import settings
from loregarden.db.migration_utils import table_columns, table_exists
from sqlalchemy import text
from sqlalchemy.engine import Connection


class PromptTable(Enum):
    """A table of prompts, and the column that holds the text."""

    AGENTS = ("studio_agents", "role_body")
    SKILLS = ("skills", "body")

    @property
    def table(self) -> str:
        return self.value[0]

    @property
    def body(self) -> str:
        return self.value[1]


HASH_COLUMN = "file_body_sha256"


def _sha256(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _has_hash(conn: Connection, prompts: PromptTable) -> bool:
    """False for a database an earlier migration is still bringing up to date."""
    return table_exists(conn, prompts.table) and HASH_COLUMN in table_columns(conn, prompts.table)


def last_matched_its_file(conn: Connection, prompts: PromptTable, row_id: str) -> bool:
    """Whether this row's body is, unedited, one that matched its file."""
    if not _has_hash(conn, prompts):
        return False
    row = conn.execute(
        text(f"SELECT {prompts.body}, {HASH_COLUMN} FROM {prompts.table} WHERE id = :id"),
        {"id": row_id},
    ).fetchone()
    return row is not None and bool(row[1]) and _sha256(row[0] or "") == row[1]


def record_matches(conn: Connection, prompts: PromptTable, files: Mapping[str, str]) -> None:
    """Record the hash of every row whose body equals its text in `files`, by slug."""
    if not _has_hash(conn, prompts):
        return
    rows = conn.execute(
        text(f"SELECT id, slug, {prompts.body}, {HASH_COLUMN} FROM {prompts.table}")
    ).fetchall()
    for row_id, slug, body, recorded in rows:
        file_text = files.get(slug)
        if file_text is None or (body or "").strip() != file_text.strip():
            continue
        if (current := _sha256(body)) != recorded:
            conn.execute(
                text(f"UPDATE {prompts.table} SET {HASH_COLUMN} = :hash WHERE id = :id"),
                {"hash": current, "id": row_id},
            )


def record_agents_matching_files(conn: Connection) -> None:
    """Record each built-in agent whose role body equals its role file."""
    paths = {
        slug: settings.seed_context_dir / str(cfg["role_file"])
        for slug, cfg in AGENTS.items()
        if cfg.get("role_file")
    }
    files = {slug: p.read_text(encoding="utf-8") for slug, p in paths.items() if p.is_file()}
    record_matches(conn, PromptTable.AGENTS, files)
