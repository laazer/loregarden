"""A control-plane push fires its pre-push hook from a checkout of the pushed commit.

blobert#117 and lore-eden#78 each failed six merge-queue pushes because the hook
ran in the workspace's primary checkout, five commits behind its remote: the
`lefthook.yml` there predated the skip for staging pushes, so the suites ran on
the stale, dirty tree. Here the hook stands in for lefthook: it runs whatever
`hook.sh` the checkout it fires in holds, as lefthook runs that checkout's
configuration.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.services.git.git_automation import push_commit_as
from loregarden.services.push_checkout import PUSH_CHECKOUT_DIR, push_checkout
from tests.worktree_helpers import commit_on, git, make_repo

#: The shared pre-push hook: run the firing checkout's own hook.sh, like lefthook.
PRE_PUSH = '#!/bin/sh\nexec sh "$(git rev-parse --show-toplevel)/hook.sh"\n'
STALE = "echo 'stale config: running the suites'; exit 1\n"
CURRENT = "echo 'current config: staging push skipped'; exit 0\n"


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    """A primary checkout behind its remote, dirty, holding the stale hook config."""
    repo = make_repo(tmp_path)
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    commit_on(repo, "main", "hook.sh", STALE)
    git(repo, "push", "-q", "-u", "origin", "main")
    hooks = Path(
        git(repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks").stdout.strip()
    )
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre-push").write_text(PRE_PUSH)
    (hooks / "pre-push").chmod(0o755)
    (repo / "seed.txt").write_text("the operator's uncommitted work\n")
    return repo


def _cut(repo: Path, name: str) -> str:
    """A commit carrying the current hook config, as the queue cuts one: no checkout."""
    git(repo, "branch", "-f", f"cut-{name}", "main")
    commit_on(repo, f"cut-{name}", "hook.sh", CURRENT)
    return commit_on(repo, f"cut-{name}", f"{name}.txt", f"{name}\n")


def _remote_head(repo: Path, branch: str) -> str:
    return git(repo, "ls-remote", "origin", f"refs/heads/{branch}").stdout.split()[0]


def test_a_stale_dirty_primary_checkout_does_not_decide_the_push(repo: Path) -> None:
    head_before = git(repo, "rev-parse", "HEAD").stdout.strip()
    staged = _cut(repo, "pr")

    pushed = push_commit_as(repo, "pr", staged)

    assert pushed.ok, pushed.detail
    assert _remote_head(repo, "pr") == staged
    # The operator's checkout is exactly as it was.
    assert git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert (repo / "seed.txt").read_text() == "the operator's uncommitted work\n"
    assert (repo / "hook.sh").read_text() == STALE


def test_the_checkout_is_reused_and_carries_nothing_from_the_last_push(repo: Path) -> None:
    first, second = _cut(repo, "one"), _cut(repo, "two")
    with push_checkout(repo, first) as checkout:
        (checkout / "left-by-a-hook.log").write_text("build output\n")
    with push_checkout(repo, second) as again:
        assert again == checkout
        assert git(again, "rev-parse", "HEAD").stdout.strip() == second
        assert not (again / "left-by-a-hook.log").exists()
        assert (again / "two.txt").exists()


def test_a_checkout_deleted_out_from_under_its_registration_is_rebuilt(repo: Path) -> None:
    staged = _cut(repo, "pr")
    with push_checkout(repo, staged) as checkout:
        pass
    git(checkout, "rev-parse", "HEAD")  # registered and usable
    for entry in sorted(checkout.rglob("*"), reverse=True):
        entry.unlink() if entry.is_file() or entry.is_symlink() else entry.rmdir()
    checkout.rmdir()

    assert push_commit_as(repo, "pr", staged).ok
    assert checkout.name == PUSH_CHECKOUT_DIR


def test_a_commit_the_checkout_cannot_reach_fails_the_push_saying_so(repo: Path) -> None:
    pushed = push_commit_as(repo, "pr", "f" * 40)

    assert not pushed.ok
    assert f"could not check out {'f' * 12} to push from" in pushed.detail
