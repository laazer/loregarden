"""A removal the stage already staged does not break the commit that follows.

`git add` of a pathspec matching nothing is fatal, not a no-op, and a path a
stage renamed or `git rm`-ed is exactly that: dirty in `git status`, absent from
both disk and the index. lg-carry-product-3279 blocked on
`pathspec '.lefthook/scripts/ts_git_diff.cjs' did not match any files` after its
implement stage renamed that gate script.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.services.git.git_commit_push_service import (
    commit_all_dirty_in,
    commit_paths_in,
)
from tests.worktree_helpers import git, make_repo

_KEPT = "kept.py"
_RENAMED_FROM = ".lefthook/scripts/ts_git_diff.cjs"
_RENAMED_TO = ".lefthook/scripts/ts_gate_scope.cjs"


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path)
    (repo / _KEPT).write_text("VALUE = 1\n")
    (repo / _RENAMED_FROM).parent.mkdir(parents=True, exist_ok=True)
    (repo / _RENAMED_FROM).write_text("// the gate's diff reader\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a gate script and a source file")
    return repo


def _head_paths(repo: Path) -> set[str]:
    """What HEAD's tree holds. Not `show --name-only`: rename detection collapses
    a rename to its new path, so that cannot tell a recorded removal from a
    missing one."""
    listed = git(repo, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    return {path for path in listed.stdout.split("\0") if path}


def test_a_staged_rename_commits_both_halves(repo: Path):
    git(repo, "mv", _RENAMED_FROM, _RENAMED_TO)

    assert commit_all_dirty_in(repo, "rename the gate's diff reader") is True

    assert _RENAMED_TO in _head_paths(repo)
    assert _RENAMED_FROM not in _head_paths(repo)
    assert git(repo, "status", "--porcelain").stdout == ""


def test_a_staged_rename_beside_an_edit_commits_both(repo: Path):
    git(repo, "mv", _RENAMED_FROM, _RENAMED_TO)
    (repo / _KEPT).write_text("VALUE = 2\n")

    assert commit_all_dirty_in(repo, "rename the reader and edit the source") is True

    assert _RENAMED_TO in _head_paths(repo)
    assert _RENAMED_FROM not in _head_paths(repo)
    assert (repo / _KEPT).read_text() == "VALUE = 2\n"
    assert git(repo, "status", "--porcelain").stdout == ""


def test_a_staged_removal_alone_still_commits(repo: Path):
    git(repo, "rm", "-q", _RENAMED_FROM)

    assert commit_all_dirty_in(repo, "drop the gate's diff reader") is True

    assert _RENAMED_FROM not in _head_paths(repo)
    assert not (repo / _RENAMED_FROM).exists()


def test_an_unstaged_deletion_is_still_recorded(repo: Path):
    (repo / _RENAMED_FROM).unlink()

    assert commit_all_dirty_in(repo, "drop the gate's diff reader") is True

    assert _RENAMED_FROM not in _head_paths(repo)


def test_scoped_commit_names_the_old_path_of_a_staged_rename(repo: Path):
    git(repo, "mv", _RENAMED_FROM, _RENAMED_TO)

    committed = commit_paths_in(repo, "rename the gate's diff reader", [_RENAMED_FROM, _RENAMED_TO])

    assert committed is True
    assert _RENAMED_TO in _head_paths(repo)
    assert _RENAMED_FROM not in _head_paths(repo)
