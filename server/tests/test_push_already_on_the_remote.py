"""A push the remote already took is not a failed publish.

Two pushes of one ref race. `push_once.py` dedupes the *suite*, but once the
winner has moved the ref, the loser's git still sends the update it planned
against the older value and the server refuses it with "cannot lock ref". Four
publishes on chat session b9c1be3d stopped at `push` that way with the work
already on the remote (lg-carry-product-3362).

The remote is a real bare repository throughout, and every read of it is a real
`git ls-remote`. A genuine refusal is a real `pre-receive` hook declining.

The won-race case cannot be staged with hooks alone: once the remote holds the
sha, real git exits 0 ("Everything up-to-date") and no hook runs — the
production refusal happens inside git's own transaction, between the plan and
the ref update. So that case is staged the other way the ticket's C5 allows: a
second clone really pushes the commit, so the remote genuinely holds it, and a
`git` shim on PATH refuses only the `push`, with the text the remote actually
sent. Every other git call, `ls-remote` included, is the real one.
"""

import os
import subprocess
from pathlib import Path

import pytest
from loregarden.services.git import git_automation, git_subprocess

#: `git` for the loser of the race: everything real except `push`, which answers
#: with what the remote sent the four publishes this ticket was filed for.
REFUSING_PUSH_SHIM = """#!/bin/sh
for arg in "$@"; do
  if [ "$arg" = "push" ]; then
    echo "remote: error: cannot lock ref 'refs/heads/feature': reference already exists" >&2
    echo "error: failed to push some refs" >&2
    exit 1
  fi
done
exec {real} "$@"
"""

#: Refuses without moving anything: a genuine failure, the remote unchanged.
PLAIN_REFUSAL = """#!/bin/sh
cat >/dev/null
echo "remote: error: pre-receive hook declined" >&2
exit 1
"""


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture(name="remote")
def remote_fixture(tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    return bare


@pytest.fixture(name="clone")
def clone_fixture(tmp_path, remote):
    """A checkout on `feature` with one unpushed commit, and `main` on the remote."""
    root = tmp_path / "work"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    _git(root, "remote", "add", "origin", str(remote))
    (root / "seed.txt").write_text("seed\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "seed")
    _git(root, "push", "-q", "origin", "main")
    _git(root, "checkout", "-q", "-b", "feature")
    (root / "work.txt").write_text("work\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "the work")
    return root


def _hook(remote: Path, body: str) -> None:
    path = remote / "hooks" / "pre-receive"
    path.write_text(body)
    path.chmod(0o755)


def _winner_pushes(clone: Path, tmp_path: Path, remote: Path) -> str:
    """A second checkout of the same commit really pushes it, and wins."""
    winner = tmp_path / "winner"
    _git(tmp_path, "clone", "-q", str(clone), str(winner))
    _git(winner, "remote", "set-url", "origin", str(remote))
    _git(winner, "push", "-q", "origin", "feature:refs/heads/feature")
    return _git(remote, "rev-parse", "refs/heads/feature")


def _refusing_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the git `run_git` spawns one that refuses only `push`; the rest is real.

    Pointed at by the binary `run_git` resolves, not by PATH alone. `run_git`
    spawns `native_git.git_binary()` as `executable=`, which on this machine is
    whatever `LOREGARDEN_GIT_BIN` names — the pre-push hook exports an absolute
    path there (`.lefthook/scripts/native-git.sh`). A shim reachable only
    through PATH is therefore never consulted under a hook, and these tests
    passed when run bare and failed inside the push they were written for.
    """
    real = git_subprocess.git_binary()
    if real == "git":
        real = subprocess.run(
            ["which", "git"], check=True, capture_output=True, text=True
        ).stdout.strip()
    binary = tmp_path / "shim"
    binary.mkdir()
    shim = binary / "git"
    shim.write_text(REFUSING_PUSH_SHIM.format(real=real))
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{binary}:{os.environ['PATH']}")
    monkeypatch.setattr(git_subprocess, "git_binary", lambda: str(shim))


def test_a_push_the_remote_already_took_is_the_step_succeeding(
    clone, remote, tmp_path, monkeypatch
):
    """C1: the push is refused, ls-remote holds exactly our tip, the step is ok."""
    tip = _winner_pushes(clone, tmp_path, remote)
    assert tip == _git(clone, "rev-parse", "feature")
    _refusing_git(tmp_path, monkeypatch)

    result = git_automation._push(clone, "feature")

    assert result.ok, result.detail
    assert tip[:12] in result.detail
    assert "already holds" in result.detail
    assert "won the race" in result.detail


def test_the_detail_does_not_read_as_this_push_having_moved_the_ref(
    clone, remote, tmp_path, monkeypatch
):
    """C1: 'pushed feature' alone would hide that another push did the work."""
    _winner_pushes(clone, tmp_path, remote)
    _refusing_git(tmp_path, monkeypatch)

    result = git_automation._push(clone, "feature")

    assert result.detail != "pushed feature"
    assert "refused the ref update" in result.detail


def test_a_refusing_push_whose_ref_holds_someone_elses_commit_still_fails(
    clone, remote, tmp_path, monkeypatch
):
    """C2 under the same shim: the ref exists, but not at the sha we carried."""
    other = _git(clone, "rev-parse", "main")
    _git(remote, "update-ref", "refs/heads/feature", other)
    _refusing_git(tmp_path, monkeypatch)

    result = git_automation._push(clone, "feature")

    assert not result.ok
    assert "cannot lock ref" in result.detail


def test_a_refusal_the_remote_did_not_take_is_still_a_failure(clone, remote):
    """C2: the remote holds no such ref, so nothing is settled."""
    _hook(remote, PLAIN_REFUSAL)

    result = git_automation._push(clone, "feature")

    assert not result.ok
    assert "pre-receive hook declined" in result.detail


def test_a_remote_holding_a_different_sha_is_still_a_failure(clone, remote):
    """C2: the ref exists and is someone else's commit — not what we pushed."""
    other = _git(clone, "rev-parse", "main")
    _git(remote, "update-ref", "refs/heads/feature", other)
    _hook(remote, PLAIN_REFUSAL)

    result = git_automation._push(clone, "feature")

    assert not result.ok
    assert "pre-receive hook declined" in result.detail


def test_a_stale_remote_tracking_ref_cannot_rescue_a_genuine_failure(clone, remote):
    """C3: the re-read is `ls-remote`, not `origin/feature`."""
    tip = _git(clone, "rev-parse", "feature")
    _git(clone, "update-ref", "refs/remotes/origin/feature", tip)
    _hook(remote, PLAIN_REFUSAL)

    result = git_automation._push(clone, "feature")

    assert _git(clone, "rev-parse", "refs/remotes/origin/feature") == tip
    assert not result.ok


def test_an_unreadable_remote_is_not_read_as_already_there(clone):
    """`ls-remote` that cannot answer means unknown, which is not success."""
    _git(clone, "remote", "set-url", "origin", str(clone / "nowhere.git"))

    result = git_automation._push(clone, "feature")

    assert not result.ok


def test_a_push_that_actually_lands_still_says_it_pushed(clone, remote):
    result = git_automation._push(clone, "feature")

    assert result.ok
    assert result.detail == "pushed feature"
    assert _git(remote, "rev-parse", "refs/heads/feature") == _git(clone, "rev-parse", "feature")
