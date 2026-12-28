"""`run_git` serializes the commands that write a repository's worktree admin area.

Git takes no lock there, and two `worktree add`s at once can leave one reading
the other's half-made entry. The race is rare (1 in 240 adds, eight at a time),
so these tests hold the lock themselves and watch a command wait for it rather
than hoping to lose the race.
"""

import subprocess
import threading
from pathlib import Path

import pytest
from loregarden.services.git.git_subprocess import (
    git_common_dir,
    run_git,
    worktree_admin_lock,
    writes_worktree_admin,
)

#: Long enough for a started thread to reach its git call even on a loaded box.
BLOCKED_FOR_SECONDS = 1.0
#: Generous: a git command on a tiny repo, after the lock is released.
FINISHES_WITHIN_SECONDS = 30.0


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        [
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return repo


class _GitInThread:
    """`run_git(args, cwd=cwd)` on a thread, with the moment it reached the call."""

    def __init__(self, args: list[str], cwd: Path) -> None:
        self.reached = threading.Event()
        self.result: subprocess.CompletedProcess | None = None
        self._thread = threading.Thread(target=self._run, args=(args, cwd), daemon=True)
        self._thread.start()
        assert self.reached.wait(FINISHES_WITHIN_SECONDS), "thread never reached run_git"

    def _run(self, args: list[str], cwd: Path) -> None:
        self.reached.set()
        self.result = run_git(args, cwd=cwd, capture_output=True, text=True, check=False)

    def finished_within(self, seconds: float) -> bool:
        self._thread.join(seconds)
        return not self._thread.is_alive()


@pytest.mark.parametrize(
    ("args", "writes"),
    [
        (["worktree", "add", "-b", "x", "/p", "main"], True),
        (["worktree", "remove", "--force", "/p"], True),
        (["worktree", "prune"], True),
        (["worktree", "move", "/p", "/q"], True),
        (["worktree", "repair"], True),
        (["-C", "/repo", "worktree", "add", "/p"], True),
        (["-c", "core.hooksPath=/dev/null", "worktree", "add", "/p"], True),
        (["worktree", "list", "--porcelain"], False),
        (["worktree", "lock", "/p"], False),
        (["worktree"], False),
        (["status"], False),
        (["log", "worktree", "add"], False),
        ([], False),
    ],
)
def test_only_commands_that_write_the_admin_area_take_the_lock(args, writes):
    assert writes_worktree_admin(args) is writes


def test_an_add_waits_for_the_lock_and_then_succeeds(repo: Path, tmp_path: Path):
    tree = tmp_path / "tree"
    common = git_common_dir(repo)
    assert common is not None
    with worktree_admin_lock(common):
        add = _GitInThread(["worktree", "add", "-q", "-b", "t", str(tree), "main"], repo)
        assert not add.finished_within(BLOCKED_FOR_SECONDS)
        assert not tree.exists()
    assert add.finished_within(FINISHES_WITHIN_SECONDS)
    assert add.result is not None and add.result.returncode == 0, add.result
    assert (tree / ".git").exists()


def test_a_linked_worktree_and_dash_c_resolve_to_the_same_lock(repo: Path, tmp_path: Path):
    tree = tmp_path / "linked"
    run_git(["worktree", "add", "-q", "--detach", str(tree), "main"], cwd=repo, check=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    common = git_common_dir(repo)
    assert common == (repo / ".git").resolve()
    assert git_common_dir(tree) == common
    assert git_common_dir(elsewhere, ["-C", str(repo)]) == common
    assert git_common_dir(elsewhere) is None


def test_a_prune_named_through_dash_c_waits_too(repo: Path, tmp_path: Path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    common = git_common_dir(repo)
    assert common is not None
    with worktree_admin_lock(common):
        prune = _GitInThread(["-C", str(repo), "worktree", "prune"], elsewhere)
        assert not prune.finished_within(BLOCKED_FOR_SECONDS)
    assert prune.finished_within(FINISHES_WITHIN_SECONDS)
    assert prune.result is not None and prune.result.returncode == 0, prune.result


def test_a_read_does_not_wait_for_the_lock(repo: Path):
    common = git_common_dir(repo)
    assert common is not None
    with worktree_admin_lock(common):
        listing = _GitInThread(["worktree", "list", "--porcelain"], repo)
        assert listing.finished_within(FINISHES_WITHIN_SECONDS)
    assert listing.result is not None and listing.result.returncode == 0


def test_an_add_outside_any_repository_fails_on_its_own(tmp_path: Path):
    """No common dir means no lock to take; git's own error still reaches the caller."""
    added = run_git(
        ["worktree", "add", str(tmp_path / "t")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert added.returncode != 0
