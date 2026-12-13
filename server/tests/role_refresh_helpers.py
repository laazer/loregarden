"""Set up a built-in agent whose role body predates a seed-file refresh."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from loregarden.config import settings
from loregarden.models.domain import StudioAgent
from loregarden.services.studio_service import seed_builtin_agents
from sqlalchemy import text
from sqlmodel import Session, select


def strip_role_marker(
    session: Session, slug: str, marker: str, *, edited_by: str | None = None
) -> int:
    """Seed the agents, drop `marker` from `slug`'s body, and return its version.

    `edited_by` records a version written by that person, which a refresh must respect.
    """
    seed_builtin_agents(session)
    agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
    agent.role_body = agent.role_body.replace(marker, "")
    session.add(agent)
    session.commit()
    if edited_by:
        session.execute(
            text(
                "INSERT INTO studio_agent_versions (id, agent_id, version, snapshot_json, "
                "created_by, change_note, created_at) VALUES (:id, :a, 99, '{}', :by, 'x', "
                "'2026-01-01')"
            ),
            {"id": str(uuid4()), "a": agent.id, "by": edited_by},
        )
        session.commit()
    return agent.version


def seed_path(rel: str) -> Path:
    """The seed file at ``rel`` under `settings.seed_context_dir`.

    NOT `settings.agent_context_dir`, and the difference is the whole point.
    `agent_context_dir` is `repo_root / agent_context`, and `repo_root` IS
    overridden by `LOREGARDEN_REPO_ROOT` (`config.py:355`) — which the CLI points
    at the PRIMARY checkout to reach the shared database. `seed_context_dir` is
    the checkout the running code ships from, resolved from `_find_repo_root()`
    and deliberately given no environment override (`config.py:141,356`).

    A migration copies its seeds from `seed_context_dir`:
    `loregarden/db/migrations_role_refresh.py:77` and every inline
    `_refresh_from_seed` read it. So an assertion about what a migration copied
    reads the file through here. Reading `agent_context_dir` instead asserts
    about a DIFFERENT FILE than the migration touched — which both rejects a
    correct change wherever the root is redirected, and cannot catch a seed
    shipping without the text its marker needs.

    Use this for an existence check or any path arithmetic; `seed_body` for the
    text. An assertion comparing a file against what a BOOT SEEDER loaded
    (`seed_builtin_agents`, `seed_builtin_skills`/`get_skill`) must NOT use
    these: those read `agent_context_dir`, and crossing the settings would
    compare two different trees. `tests/test_migration_seed_dir.py` holds that
    rule and the census over it.
    """
    return settings.seed_context_dir / rel


def seed_body(rel: str) -> str:
    """The text of the seed file at ``rel``, read through `seed_path`."""
    return seed_path(rel).read_text(encoding="utf-8")
