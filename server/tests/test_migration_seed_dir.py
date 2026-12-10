"""A migration reads the seed files that ship with it, wherever `repo_root` points.

The CLI points `repo_root` at the primary checkout to reach the shared database.
Run from a worktree, a migration that read seeds from there copied a primary
checkout's older files, or found none, and was recorded as applied anyway.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from loregarden.config import settings
from loregarden.db.versions.person_judged_criteria import ROLES
from loregarden.db.versions.person_judgment_roles_again import m_person_judgment_roles_again
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.repo_paths import REPO_ROOT
from tests.role_refresh_helpers import strip_role_marker

CODE_CHECKOUT = REPO_ROOT


def test_seeds_come_from_the_running_code_not_repo_root(tmp_path):
    env = os.environ | {"LOREGARDEN_REPO_ROOT": str(tmp_path)}
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "from loregarden.config import settings; "
            "print(settings.agent_context_dir); print(settings.seed_context_dir)",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        cwd=CODE_CHECKOUT / "server",
    )
    agent_context, seed = out.stdout.split()
    assert Path(agent_context) == tmp_path / "agent_context"
    assert Path(seed) == CODE_CHECKOUT / "agent_context"


def test_a_role_refresh_ignores_an_agent_context_without_the_change(isolated_db, tmp_path):
    with Session(isolated_db) as session:
        for slug, (_, marker) in ROLES.items():
            strip_role_marker(session, slug, marker)
    with mock.patch.object(settings, "agent_context_dir", tmp_path), isolated_db.begin() as conn:
        m_person_judgment_roles_again(conn)
    with Session(isolated_db) as session:
        for slug, (_, marker) in ROLES.items():
            agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
            assert marker in agent.role_body, slug


def test_a_migrations_own_tests_read_the_seed_the_migration_reads(tmp_path):
    """A seed assertion must name `seed_context_dir`, the checkout the code ships
    from, not `agent_context_dir`, which `LOREGARDEN_REPO_ROOT` redirects.

    Two defects in one, and the second outlives the first. A test helper reading
    `agent_context_dir` FAILS wherever repo_root is pointed elsewhere — which is
    where the gate reruns it, so a correct change is rejected. And even where it
    passes it is asserting about a DIFFERENT FILE than the migration will copy,
    so it cannot catch a seed that ships without the text its marker needs.

    The pattern, not the one site: every module whose migration refreshes a role
    from a seed is checked, so a fix cannot land on one and leave the rest.
    """
    from loregarden.db.versions import gatekeeper_findings_test_rule, surface_record_roles

    modules = {
        "test_surface_record_roles_migration": surface_record_roles.REFRESHES,
        "test_gatekeepers_findings_test_migration": (gatekeeper_findings_test_rule.REFRESHES),
    }
    with mock.patch.object(settings, "agent_context_dir", tmp_path / "elsewhere"):
        for module_name, refreshes in modules.items():
            module = __import__(f"tests.{module_name}", fromlist=["_seed"])
            for _slug, role_file, marker in refreshes:
                body = module._seed(role_file)
                assert marker in body, (
                    f"{module_name}._seed({role_file!r}) must read "
                    f"settings.seed_context_dir, the checkout this code ships from. "
                    f"Reading agent_context_dir makes the assertion depend on where "
                    f"LOREGARDEN_REPO_ROOT points, and the gate points it elsewhere."
                )
