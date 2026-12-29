"""A branch that edits a prompt file must carry the migration that delivers it.

Agents run on database rows, so a file edit alone changes no existing install.
The learning agent ran on a corrected-in-the-file prompt for months because
nothing asked for the migration.

Run rather than pattern-matched: each prompt this branch edited is put back to
its text on main, the migrations this branch adds are run, and the row must then
equal the file. That catches a missing migration and also one whose marker main's
text already contains, which `refresh_role_from_seed` skips without writing.
"""

from __future__ import annotations

import inspect
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.migrations import MIGRATIONS
from loregarden.db.versions.resync_verification_brief import (
    SKILL_SLUG,
    m_resync_verification_brief,
)
from loregarden.db.versions.stale_learning_and_debugger_roles import (
    m_stale_learning_and_debugger_roles,
)
from loregarden.models.domain import Skill, StudioAgent
from loregarden.services.doctor_live_prompts import drifted_prompts
from loregarden.services.skill_service import parse_skill_markdown, seed_builtin_skills
from loregarden.services.studio_service import seed_builtin_agents
from sqlalchemy import Connection
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT, existing_base_ref

VERSIONS_DIR = "server/loregarden/db/versions"
ROLE_SLUGS = {f"agent_context/{cfg['role_file']}": slug for slug, cfg in AGENTS.items()}


def _git(*args: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    return subprocess.run(
        ["git", *args], cwd=OWN_CHECKOUT_ROOT, env=env, check=True, capture_output=True, text=True
    ).stdout


def _skill_slug(path: str) -> str | None:
    parts = Path(path).parts
    is_skill = len(parts) == 4 and parts[:2] == ("agent_context", "skills")
    return parts[2] if is_skill and parts[3] == "SKILL.md" else None


def _edited_prompts(base: str) -> dict[str, str]:
    """Each prompt file this checkout modified since `base`, with its text there.

    Modified only: a new prompt is seeded from its file, so it needs no migration.
    """
    changed = _git("diff", "--name-only", "--diff-filter=M", base, "--", "agent_context")
    return {
        path: _git("show", f"{base}:{path}")
        for path in changed.splitlines()
        if path in ROLE_SLUGS or _skill_slug(path)
    }


def _added_migrations(base: str) -> list[Callable[[Connection], None]]:
    """The migrations whose module `base` does not have, in the order they apply."""
    known = set(_git("ls-tree", "-r", "--name-only", base, "--", VERSIONS_DIR).splitlines())
    sources = ((inspect.getsourcefile(migrate), migrate) for _id, migrate in MIGRATIONS)
    return [
        migrate
        for source, migrate in sources
        if source
        and Path(source).parent.name == "versions"
        and f"{VERSIONS_DIR}/{Path(source).name}" not in known
    ]


def undelivered(engine, edited: dict[str, str], migrations) -> list[str]:
    """The edited prompts whose row still differs from the file after `migrations`."""
    with Session(engine) as session:
        seed_builtin_agents(session)
        seed_builtin_skills(session)
        names = set()
        for path, old_text in edited.items():
            if slug := ROLE_SLUGS.get(path):
                row = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
                row.role_body = old_text
                names.add(f"agent {slug}")
            else:
                slug = _skill_slug(path)
                row = session.exec(select(Skill).where(Skill.slug == slug)).one()
                row.body = parse_skill_markdown(slug, old_text).body
                names.add(f"skill {slug}")
            session.add(row)
        session.commit()
    with engine.begin() as conn:
        for migrate in migrations:
            migrate(conn)
    with Session(engine) as session:
        return sorted(p.file for p in drifted_prompts(session) if p.name in names)


def test_every_prompt_this_branch_edits_reaches_an_existing_install(isolated_db):
    base = _git("merge-base", existing_base_ref(OWN_CHECKOUT_ROOT), "HEAD").strip()
    missing = undelivered(isolated_db, _edited_prompts(base), _added_migrations(base))
    assert not missing, (
        f"these prompt files changed and no migration on this branch delivers them: {missing}. "
        "Agents run on the database row, so an existing install keeps the old text. Add a module "
        "in server/loregarden/db/versions/ that calls `refresh_role_from_seed` (an agent; its "
        "marker must be text main's version does not contain) or `resync_skill` (a skill)."
    )


ROLE_PATH = "agent_context/agents/9_learning/learning_v1.md"
SKILL_PATH = f"agent_context/skills/{SKILL_SLUG}/SKILL.md"


@pytest.mark.parametrize("path", [ROLE_PATH, SKILL_PATH])
def test_an_edit_with_no_migration_is_caught(isolated_db, path):
    assert undelivered(isolated_db, {path: "old text"}, []) == [path.removeprefix("agent_context/")]


def test_an_edit_with_its_migration_passes(isolated_db):
    edited = {ROLE_PATH: "old text", SKILL_PATH: "old text"}
    migrations = [m_stale_learning_and_debugger_roles, m_resync_verification_brief]
    assert undelivered(isolated_db, edited, migrations) == []


def test_a_migration_whose_marker_main_already_had_is_caught(isolated_db):
    edited = {ROLE_PATH: "old text naming checkpoint_protocol_v1.md"}
    assert undelivered(isolated_db, edited, [m_stale_learning_and_debugger_roles]) == [
        "agents/9_learning/learning_v1.md"
    ]


def test_the_git_readers_see_real_history():
    """The commit that corrected the learning prompt with no migration, replayed."""
    assert ROLE_PATH in ROLE_SLUGS
    first = _git("log", "--diff-filter=A", "--format=%H", "--", ROLE_PATH).split()[-1]
    assert ROLE_PATH in _edited_prompts(first)
    assert m_resync_verification_brief in _added_migrations(first)
