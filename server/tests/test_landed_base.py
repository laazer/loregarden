"""An integration branch is cut from, and refreshed with, the base origin has landed.

Real repositories: a bare origin, the workspace's clone of it, and a second clone
standing in for the merge queue, which lands on origin while the workspace's
local `main` stays where it was (blobert's was ten commits behind, 2026-12-18).
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import Ticket, WorkItemType, Workspace
from loregarden.services.git.git_subprocess import scrubbed_git_env
from loregarden.services.git.landed_base import landed_base_tips
from loregarden.services.target_branch import resolve_target_branch
from sqlmodel import Session


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=scrubbed_git_env()
    ).stdout.strip()


def _identify(repo: Path) -> None:
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture(name="repos")
def repos_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """(the workspace's clone, a clone that lands on origin), both on `main`."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    _identify(seed)
    _commit(seed, "README.md")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    clones = []
    for name in ("workspace", "lander"):
        clone = tmp_path / name
        _git(tmp_path, "clone", "-q", str(origin), str(clone))
        _identify(clone)
        clones.append(clone)
    return clones[0], clones[1]


def _land(lander: Path, name: str) -> str:
    """Land a commit on origin's main, the way the merge queue does."""
    sha = _commit(lander, name)
    _git(lander, "push", "-q", "origin", "main")
    return sha


@pytest.fixture(name="task")
def task_fixture(db_session: Session, repos: tuple[Path, Path]) -> tuple[Ticket, Workspace]:
    workspace = Workspace(slug="landed-base", name="Landed base", repo_path=str(repos[0]))
    db_session.add(workspace)
    db_session.commit()
    tickets = []
    for external_id, kind, parent in (
        ("lb-ms-1", WorkItemType.MILESTONE, None),
        ("lb-tk-1", WorkItemType.TASK, "lb-ms-1"),
    ):
        ticket = Ticket(
            external_id=external_id,
            title=external_id,
            workspace_id=workspace.id,
            work_item_type=kind,
            parent_ticket_id=next((t.id for t in tickets if t.external_id == parent), None),
        )
        db_session.add(ticket)
        db_session.commit()
        tickets.append(ticket)
    return tickets[1], workspace


def test_a_tree_is_cut_from_what_origin_landed_when_local_main_is_behind(
    db_session: Session, repos, task
):
    """blobert's canary ran a handoff gate from before blobert#119 this way."""
    workspace_repo, lander = repos
    local_main = _git(workspace_repo, "rev-parse", "main")
    landed = _land(lander, "landed-fix.txt")

    branch = resolve_target_branch(db_session, task[0], task[1], repo_root=workspace_repo)

    assert _git(workspace_repo, "rev-parse", branch) == landed
    assert _git(workspace_repo, "rev-parse", "main") == local_main, "local main is never moved"


def test_an_existing_tree_takes_in_what_origin_landed_since(db_session: Session, repos, task):
    """blobert's integration branches lacked blobert#118 and failed its pre-push this way."""
    workspace_repo, lander = repos
    branch = resolve_target_branch(db_session, task[0], task[1], repo_root=workspace_repo)
    landed = _land(lander, "landed-later.txt")

    resolve_target_branch(db_session, task[0], task[1], repo_root=workspace_repo)

    tip = _git(workspace_repo, "rev-parse", branch)
    assert _git(workspace_repo, "merge-base", "--is-ancestor", landed, tip) == ""


def test_local_commits_origin_lacks_keep_the_local_base(db_session: Session, repos):
    workspace_repo, lander = repos
    _land(lander, "landed.txt")
    unpushed = _commit(workspace_repo, "unpushed.txt")

    tips = landed_base_tips(workspace_repo, "integration/x", "main")

    assert tips.of("main") == unpushed, "a person's unpushed work decides; it is not dropped"


def test_a_repository_with_no_origin_keeps_its_local_base_quietly(
    repos, caplog: pytest.LogCaptureFixture
):
    workspace_repo, _ = repos
    _git(workspace_repo, "remote", "remove", "origin")
    local_main = _git(workspace_repo, "rev-parse", "main")

    with caplog.at_level(logging.WARNING):
        tips = landed_base_tips(workspace_repo, "integration/x", "main")

    assert tips.of("main") == local_main
    assert not caplog.records, "no origin is a workspace's own choice, not a failure"


def test_a_fetch_that_fails_keeps_the_local_base_and_says_so(
    repos, caplog: pytest.LogCaptureFixture
):
    workspace_repo, _ = repos
    _git(workspace_repo, "remote", "set-url", "origin", str(workspace_repo.parent / "gone.git"))
    local_main = _git(workspace_repo, "rev-parse", "main")

    with caplog.at_level(logging.WARNING):
        tips = landed_base_tips(workspace_repo, "integration/x", "main")

    assert tips.of("main") == local_main
    assert any("takes local main" in r.getMessage() for r in caplog.records)
