"""Drive wakes for commits a thread left in a checkout of its own, never pushed.

On PR #1393 (2026-12-15) the Drive thread added a worktree on the tree's PR
head, committed three fixes there, reported them, and never pushed them:
`unpushed_thread_work` reads only the run's own worktree.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.services.drive_side_worktrees import unpushed_side_work
from tests.worktree_helpers import git, make_repo

PUBLISHED = "publish/integration/lg-root-1"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository whose remote carries the tree's published branch."""
    repo = make_repo(tmp_path)
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "integration/lg-root-1")
    (repo / "tree.txt").write_text("tree\n")
    git(repo, "add", "tree.txt")
    git(repo, "commit", "-qm", "the tree")
    git(repo, "push", "-q", "origin", f"HEAD:refs/heads/{PUBLISHED}")
    git(repo, "checkout", "-q", "main")
    git(repo, "fetch", "-q", "origin")
    return repo


def _side_checkout(repo: Path, tmp_path: Path, onto: str, name: str = "side") -> Path:
    """A worktree added on ``onto`` with one commit no remote has."""
    side = tmp_path / name
    git(repo, "worktree", "add", "-q", "--detach", str(side), onto)
    (side / "fix.py").write_text("x = 1\n")
    git(side, "add", "fix.py")
    git(side, "commit", "-qm", "a fix nobody pushed")
    return side


def test_a_commit_on_top_of_a_carried_branch_is_side_work(repo, tmp_path):
    side = _side_checkout(repo, tmp_path, f"origin/{PUBLISHED}")

    work = unpushed_side_work(repo, "main", [PUBLISHED])

    assert work is not None
    assert Path(work.path).resolve() == side.resolve()
    assert work.onto == f"origin/{PUBLISHED}"
    assert work.commits == 1
    assert work.head == git(side, "rev-parse", "HEAD").stdout.strip()


def test_side_work_once_pushed_is_not_side_work(repo, tmp_path):
    side = _side_checkout(repo, tmp_path, f"origin/{PUBLISHED}")
    git(side, "push", "-q", "origin", f"HEAD:refs/heads/{PUBLISHED}")
    git(repo, "fetch", "-q", "origin")

    assert unpushed_side_work(repo, "main", [PUBLISHED]) is None


def test_a_checkout_on_a_branch_this_initiative_does_not_carry_is_not_its_work(repo, tmp_path):
    _side_checkout(repo, tmp_path, "origin/main")

    assert unpushed_side_work(repo, "main", [PUBLISHED]) is None


def test_a_checkout_sitting_on_the_remote_tip_is_not_side_work(repo, tmp_path):
    side = tmp_path / "clean"
    git(repo, "worktree", "add", "-q", "--detach", str(side), f"origin/{PUBLISHED}")

    assert unpushed_side_work(repo, "main", [PUBLISHED]) is None
