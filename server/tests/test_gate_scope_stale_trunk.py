"""A gate's branch scope is what the branch added, even when the local trunk lags.

The dev server's own checkout holds `main` and follows `origin/main` on its own
schedule, so in a linked worktree the local `main` ref can sit behind a remote
trunk the branch has already merged. Diffing from `merge-base(main, HEAD)` then
grades every commit main landed since as the branch's own work: a stage was
refused over a test it never touched, byte-identical to `origin/main`.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
from loregarden.services.git.git_subprocess import run_git
from tests.repo_paths import OWN_CHECKOUT_ROOT

_SCRIPTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
diff = importlib.import_module("precommit_git_diff")


def _git(repo: Path, *args: str) -> str:
    return run_git(list(args), cwd=repo, check=True, capture_output=True, text=True).stdout


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(f"# {name}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    """`main` at the fork point; `origin/main` one commit past it; the branch checked out."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _commit(repo, "base.py")
    _git(repo, "checkout", "-qb", "upstream")
    upstream = _commit(repo, "landed_on_main.py")
    _git(repo, "update-ref", "refs/remotes/origin/main", upstream)
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "-qD", "upstream")
    _git(repo, "checkout", "-qb", "ticket")
    _commit(repo, "own_work.py")
    return repo


def _paths(repo: Path) -> list[str]:
    return sorted(diff.resolve_scope(repo, diff.WORKTREE, "main").paths)


def test_a_merged_remote_trunk_is_not_graded_as_the_branchs_work(repo: Path) -> None:
    """Weakness: the fork point is taken from the stale local `main` alone."""
    _git(repo, "merge", "-q", "--no-ff", "-m", "refresh from main", "origin/main")
    assert _paths(repo) == ["own_work.py"]


def test_an_unmerged_remote_trunk_changes_nothing(repo: Path) -> None:
    """Weakness: preferring `origin/main` outright would list its commits as reverted work."""
    assert _paths(repo) == ["own_work.py"]


def test_a_local_trunk_ahead_of_the_remote_is_still_the_fork_point(repo: Path) -> None:
    """Weakness: always taking the remote's merge base would grade a merged local `main`."""
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "local_only.py")
    _git(repo, "checkout", "-q", "ticket")
    _git(repo, "merge", "-q", "--no-ff", "-m", "refresh from local main", "main")
    assert _paths(repo) == ["own_work.py"]


def test_without_a_remote_trunk_the_local_one_decides(repo: Path) -> None:
    """Weakness: asking git about a missing `origin/main` must not degrade the scope."""
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    scope = diff.resolve_scope(repo, diff.WORKTREE, "main")
    assert sorted(scope.paths) == ["own_work.py"]
    assert not scope.degraded
