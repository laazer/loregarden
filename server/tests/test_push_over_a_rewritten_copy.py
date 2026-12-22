"""A publish refused only because the remote holds a rewritten copy of its own work.

On 2026-12-15 and 2026-12-16 a Drive thread's publish was refused as
non-fast-forward four times with no live merge-queue entry: a failed entry had
left the queue's staged cut on the PR branch, or the agent's own background push
of its pre-rebase commit had landed after the rebase. The remote held nothing the
branch lacked, so the push replaces it, leased on that exact commit. A remote
holding anyone's other work is still a refusal.

Everything is real git against a real bare remote.
"""

import subprocess
from pathlib import Path

import pytest
from loregarden.services.git import git_automation


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(root: Path, name: str, body: str, message: str) -> str:
    (root / name).write_text(body)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture(name="remote")
def remote_fixture(tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    return bare


@pytest.fixture(name="clone")
def clone_fixture(tmp_path, remote):
    """`feature` with two commits, pushed; then `main` moves on the remote."""
    root = tmp_path / "work"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    _git(root, "remote", "add", "origin", str(remote))
    _commit(root, "seed.txt", "seed\n", "seed")
    _git(root, "push", "-q", "origin", "main")
    _git(root, "checkout", "-q", "-b", "feature")
    _commit(root, "a.txt", "a\n", "first half")
    _commit(root, "b.txt", "b\n", "second half")
    _git(root, "push", "-q", "origin", "feature")
    _git(root, "checkout", "-q", "main")
    _commit(root, "main.txt", "main moved\n", "main moves on")
    _git(root, "push", "-q", "origin", "main")
    _git(root, "checkout", "-q", "feature")
    return root


def _remote_tip(remote: Path) -> str:
    return _git(remote, "rev-parse", "refs/heads/feature")


def test_a_remote_holding_the_commits_from_before_a_rebase_is_replaced(clone, remote):
    """The agent rebased; its own earlier push of the old commits landed after."""
    before = _remote_tip(remote)
    _git(clone, "rebase", "-q", "main")
    tip = _git(clone, "rev-parse", "HEAD")
    assert tip != before

    result = git_automation._push(clone, "feature")

    assert result.ok, result.detail
    assert _remote_tip(remote) == tip
    assert before[:12] in result.detail
    assert "holds nothing that main and this branch do not" in result.detail


def test_a_remote_holding_the_queues_squashed_cut_is_replaced(clone, remote, tmp_path):
    """A failed queue entry left its staged cut (the branch squashed onto main) behind."""
    stager = tmp_path / "stager"
    _git(tmp_path, "clone", "-q", str(remote), str(stager))
    _git(stager, "config", "user.email", "q@example.com")
    _git(stager, "config", "user.name", "Queue")
    _git(stager, "merge", "-q", "--squash", "origin/feature")
    _git(stager, "commit", "-q", "-m", "chat: the PR's title")
    _git(stager, "push", "-q", "-f", "origin", "HEAD:refs/heads/feature")
    cut = _remote_tip(remote)
    _commit(clone, "c.txt", "c\n", "the next fix")
    tip = _git(clone, "rev-parse", "HEAD")

    result = git_automation._push(clone, "feature")

    assert result.ok, result.detail
    assert _remote_tip(remote) == tip
    assert cut[:12] in result.detail


def test_a_remote_holding_someone_elses_commit_is_still_refused(clone, remote, tmp_path):
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", "-b", "feature", str(remote), str(other))
    _git(other, "config", "user.email", "o@example.com")
    _git(other, "config", "user.name", "Other")
    theirs = _commit(other, "theirs.txt", "theirs\n", "their own change")
    _git(other, "push", "-q", "origin", "feature")
    _commit(clone, "c.txt", "c\n", "my next fix")

    result = git_automation._push(clone, "feature")

    assert not result.ok
    assert _remote_tip(remote) == theirs


def test_a_remote_whose_merge_brings_in_other_work_is_still_refused(clone, remote, tmp_path):
    """A merge of main alone would be a copy; this one also brings a side branch's file."""
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", "-b", "feature", str(remote), str(other))
    _git(other, "config", "user.email", "o@example.com")
    _git(other, "config", "user.name", "Other")
    _git(other, "checkout", "-q", "-b", "side", "origin/main")
    _commit(other, "side.txt", "side\n", "work from elsewhere")
    _git(other, "checkout", "-q", "feature")
    _git(other, "merge", "-q", "--no-edit", "side")
    _git(other, "push", "-q", "origin", "feature")
    merged = _remote_tip(remote)
    _git(clone, "commit", "-q", "--amend", "-m", "second half, reworded")

    result = git_automation._push(clone, "feature")

    assert not result.ok
    assert _remote_tip(remote) == merged


def test_a_remote_that_conflicts_with_the_branch_is_still_refused(clone, remote, tmp_path):
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", "-b", "feature", str(remote), str(other))
    _git(other, "config", "user.email", "o@example.com")
    _git(other, "config", "user.name", "Other")
    theirs = _commit(other, "a.txt", "their a\n", "their edit to a")
    _git(other, "push", "-q", "origin", "feature")
    _commit(clone, "a.txt", "my a\n", "my edit to a")

    result = git_automation._push(clone, "feature")

    assert not result.ok
    assert _remote_tip(remote) == theirs
