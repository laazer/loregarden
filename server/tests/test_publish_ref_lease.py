"""A publish ref is moved under a lease on the value the landing read before it cut.

`push_commit_as` already takes a ``lease``, and `merge_queue_loop` already passes
one; `publish_tree` passed none, so the lease was a value `ls-remote` read
microseconds before the push — always satisfied, so the later of two landings
always won, whatever it was carrying (lg-milestone-that-3350).

The lease a publish stands behind is the publish ref as it was *before* the cut:
a second landing that pushed in between moved it, and the loser's push is then
refused by git rather than clobbering the winner.

Two halves here: the census of writers that can move a `publish/` ref (so a new
one fails this file until it leases), and what the read does when it fails.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services import publish_tree as publish_tree_module
from loregarden.services.git import git_automation
from loregarden.services.git.git_automation import push_commit_as
from loregarden.services.git.git_call_index import RefWrite, index_git_calls
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.publish_tree import publish_tree, read_publish_lease
from sqlmodel import Session
from tests.tree_publish_helpers import (
    clear_process_state,
    landed_tree,
    make_workspace,
    repo_with_remote,
)
from tests.worktree_helpers import git

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"

PUSH_ONLY = {"commit": True, "push": True, "open_pr": False}


@pytest.fixture(autouse=True)
def _fresh_process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "publish-lease")


def _sha(repo, ref="HEAD") -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def _remote_sha(repo, branch) -> str:
    out = git(repo, "ls-remote", "origin", f"refs/heads/{branch}").stdout.split()
    return out[0] if out else ""


# --- AC4: the census of writers that can move a `publish/` ref -----------------------------


#: Every function where a leased or forced push runs, read from the git call
#: index (`index_git_calls`, the census `test_landing_survival.py` walks for ref
#: writes), and why it cannot move a `publish/<branch>` ref without a lease the
#: landing can stand behind. A new publish-ref writer fails the test below until
#: it is listed here with its reason.
#:
#: `RefWrite.PUSH_FORCE` is the whole census because a plain push is not a way to
#: clobber a winner: each publish cuts a NEW commit on the base rather than a
#: descendant of the last, so a plain push of one over another is a
#: non-fast-forward and git refuses it outright. Only a forced push — leased or
#: not — can move a `publish/` ref off what it holds.
KNOWN_FORCED_PUSHERS = {
    "services/git/git_automation.py:push_commit_as": (
        "the only path that writes a publish/ ref: leases on `lease` when the caller passes one, "
        "and `publish_tree` now does — the value of the publish ref read before the cut"
    ),
    "services/git/git_automation.py:publish_branch": (
        "`_replace_copy` inside `_push`, reached only when `head` is empty — a branch pushed with "
        "its own history. A tree publish always passes its cut, so this never writes publish/"
    ),
    "services/git/git_automation.py:publish_run": (
        "same `_replace_copy`, for a chat thread's own PR branch, leased on the exact remote "
        "commit just judged a copy of its work"
    ),
}


@pytest.fixture(name="forced_pushers", scope="module")
def forced_pushers_fixture() -> set[str]:
    """Every package function whose indexed git calls force-push.

    Module-scoped, so the whole-package index (about 2s of parsing on a quiet
    machine, 11s on a loaded CI runner) is setup rather than the census's call,
    which the per-test ceiling times (`tests/slow_test_ceiling.py`); the same
    shape as `local_ref_writers` in `test_ref_move_brings_its_checkouts_along.py`.
    """
    return {
        f"{Path(call.path).relative_to(PACKAGE.name)}:{call.function}"
        for call in index_git_calls(PACKAGE)
        if call.ref_write is RefWrite.PUSH_FORCE
    }


def test_every_forced_push_that_could_write_a_publish_ref_is_accounted_for(forced_pushers):
    """AC4. The enumeration, not the one writer this incident happened to use.

    A second publish-ref writer added with no lease is the whole defect coming
    back, and a per-site criterion cannot see one nobody listed.
    """
    assert forced_pushers == set(KNOWN_FORCED_PUSHERS)


def test_a_publish_leases_on_the_publish_ref_as_it_stood_before_the_cut(session, workspace, repo):
    """AC4. The lease is read before `squash_onto`, and it is what the push carries.

    Read after the cut, or read inside `push_commit_as` as it was before, the
    lease is satisfied by whatever a second landing pushed in between, which is
    exactly the clobber.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    # A tip already on the publish ref: the lease must name it, not "".
    already = _sha(repo, "main")
    git(repo, "push", "-q", "origin", f"{already}:refs/heads/{publish_ref_for(target)}")
    leases: list[object] = []

    def record(repo_root, branch, head, *, base="main", lease=None):
        leases.append(lease)
        return push_commit_as(repo_root, branch, head, base=base, lease=lease)

    with mock.patch.object(git_automation, "push_commit_as", side_effect=record):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and not outcome.skipped, outcome.detail
    assert leases == [already], "the push did not lease on the pre-cut publish ref"


def test_a_cut_pushed_against_a_moved_publish_ref_is_refused_by_git(repo):
    """AC4. The lease is the mechanism, so prove git enforces it, not just that we pass it.

    A lease threaded through to a `push_commit_as` that ignores it, or a
    `--force` that drops it, passes every assertion above.
    """
    first = _sha(repo, "main")
    git(repo, "push", "-q", "origin", f"{first}:refs/heads/publish/x")
    moved = git(repo, "commit-tree", f"{first}^{{tree}}", "-p", first, "-m", "someone else")
    moved_sha = moved.stdout.strip()
    git(repo, "push", "-q", "-f", "origin", f"{moved_sha}:refs/heads/publish/x")

    refused = push_commit_as(repo, "publish/x", first, lease=first)

    assert not refused.ok, "the stale lease was satisfied anyway"
    assert _remote_sha(repo, "publish/x") == moved_sha, "the winner's tip was overwritten"


# --- AC5: a read that failed is None, never "" ---------------------------------------------


def test_an_absent_publish_ref_leases_on_absence(repo):
    """AC5's other side: "" is the right lease for a ref that is genuinely not there.

    The first publish of a tree has no publish ref to lease on, and must still
    push. A read that answered None for absence would hand every first publish
    back to `push_commit_as`'s own fresh read, which is the defect.
    """
    assert read_publish_lease(repo, "integration/never-published") == ""


def test_a_publish_ref_that_exists_leases_on_what_it_holds(repo):
    head = _sha(repo, "main")
    git(repo, "push", "-q", "origin", f"{head}:refs/heads/{publish_ref_for('integration/x')}")

    assert read_publish_lease(repo, "integration/x") == head


def test_an_ls_remote_that_fails_leaves_the_lease_none_and_says_so(repo, caplog):
    """AC5. Unknown is not absent.

    `""` and `None` are not interchangeable: `""` is a lease on the ref being
    absent, and `None` hands the read back to `push_commit_as`, which behaves as
    it does today. A read failure answered `""` would refuse every publish whose
    ref exists — see the test below for git's own answer.
    """
    broken = subprocess.CompletedProcess(["git"], 128, stdout="", stderr="fatal: no remote")

    with caplog.at_level(logging.WARNING):
        with mock.patch.object(publish_tree_module, "run_git", return_value=broken):
            lease = read_publish_lease(repo, "integration/x")

    assert lease is None, "a failed read must not read as 'the ref is absent'"
    said = [r for r in caplog.records if "integration/x" in r.getMessage()]
    assert said, "a read that failed was swallowed"
    assert all(r.levelno >= logging.WARNING for r in said), [r.levelname for r in said]


def test_an_empty_lease_against_an_occupied_publish_ref_is_refused_by_git(repo):
    """AC5, measured: what `""` actually does, since the lease direction is the point.

    `--force-with-lease=<ref>:` expects the ref to be absent, so `""` against a
    ref that holds a commit is rejected as stale info. That makes `""` on a
    failed read fail *closed* — the publish is refused and a card sends a person
    to republish a tree that is fine — rather than fail open as the criterion's
    wording says. Either way `""` is the wrong answer for "I could not read it",
    and this is the behaviour a reader of that wording needs on record.
    """
    head = _sha(repo, "main")
    git(repo, "push", "-q", "origin", f"{head}:refs/heads/publish/y")
    other = git(repo, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "to publish")

    refused = push_commit_as(repo, "publish/y", other.stdout.strip(), lease="")

    assert not refused.ok
    assert _remote_sha(repo, "publish/y") == head


def test_a_lease_of_none_reads_the_remote_itself_and_pushes(repo):
    """AC5. "the push then behaves as it does today" — the fallback still works."""
    head = _sha(repo, "main")
    git(repo, "push", "-q", "origin", f"{head}:refs/heads/publish/z")
    other = git(repo, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "to publish")
    cut = other.stdout.strip()

    pushed = push_commit_as(repo, "publish/z", cut, lease=None)

    assert pushed.ok, pushed.detail
    assert _remote_sha(repo, "publish/z") == cut
