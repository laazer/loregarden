"""The landed branch sweep: which untracked local branches it deletes, and which it leaves.

Real repositories, as in `test_worktree_sweep`. GitHub is the one thing mocked:
the fixture's remote is a local bare repository with no pull requests to list.
"""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import TicketState, Worktree, WorktreeState
from loregarden.services import landed_branch_sweep
from loregarden.services.github_pr_listing import (
    GitHubReadError,
    PrListingState,
    PullRequestListing,
)
from loregarden.services.landed_branch_sweep import sweep_landed_branches
from sqlmodel import Session
from tests.factories import make_agent_run, make_ticket, make_workspace
from tests.worktree_helpers import git, make_repo

DAY = 24 * 3600
#: Past the 14-day window for a branch made just now.
LATER = 15 * DAY


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(isolated_db, repo):
    with Session(isolated_db) as session:
        yield session, make_workspace(session, slug="proj", repo_path=str(repo))


@pytest.fixture(name="session")
def session_fixture(workspace):
    return workspace[0]


@pytest.fixture(name="open_prs", autouse=True)
def open_prs_fixture():
    """GitHub's answer: nothing open, until a test says otherwise."""
    with mock.patch.object(landed_branch_sweep, "list_open_pull_requests") as listed:
        listed.return_value = PullRequestListing(PrListingState.COMPLETE, [], 0)
        yield listed


def _branch(repo: Path, name: str, *, landed: bool = True) -> str:
    """A branch with one commit, squash-merged into main when `landed`. Returns its tip."""
    git(repo, "checkout", "-q", "-b", name)
    (repo / f"{name.replace('/', '-')}.txt").write_text(f"{name}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"work on {name}")
    git(repo, "checkout", "-q", "main")
    if landed:
        git(repo, "merge", "-q", "--squash", name)
        git(repo, "commit", "-q", "-m", f"squash {name}")
    return git(repo, "rev-parse", name).stdout.strip()


def _add_origin(repo: Path) -> None:
    bare = repo.parent / "origin.git"
    git(repo, "clone", "-q", "--bare", str(repo), str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "fetch", "-q", "origin")


def _has(repo: Path, branch: str) -> bool:
    return bool(git(repo, "branch", "--list", branch).stdout.strip())


def _sweep(session: Session, after: float = LATER) -> landed_branch_sweep.BranchSweepReport:
    return sweep_landed_branches(session, now=time.time() + after, idle_hours=14 * 24)


def test_a_squash_merged_branch_nothing_tracks_is_deleted_and_its_commit_logged(
    session, repo, caplog
):
    tip = _branch(repo, "fix/thing")

    assert _sweep(session).deleted == ["proj:fix/thing"]
    assert not _has(repo, "fix/thing")
    assert tip in caplog.text


def test_unlanded_work_is_kept(session, repo):
    _branch(repo, "fix/thing", landed=False)

    assert _sweep(session).deleted == []
    assert _has(repo, "fix/thing")


def test_a_branch_moved_inside_the_window_is_kept(session, repo):
    _branch(repo, "fix/thing")

    assert _sweep(session, after=13 * DAY).deleted == []
    assert _has(repo, "fix/thing")


def test_a_branch_just_cut_from_an_old_commit_is_kept(session, repo):
    """It changes nothing yet, so content alone calls it landed: only its reflog says it is new."""
    git(repo, "branch", "fix/just-started")
    real = landed_branch_sweep._untracked_branches

    def with_an_old_commit(*args):
        return [replace(branch, committed_at=0.0) for branch in real(*args)]

    with mock.patch.object(landed_branch_sweep, "_untracked_branches", with_an_old_commit):
        assert _sweep(session, after=0).deleted == []
    assert _has(repo, "fix/just-started")


def test_a_branch_with_no_reflog_is_kept_and_said(session, repo, caplog):
    _branch(repo, "fix/thing")
    (repo / ".git/logs/refs/heads/fix/thing").unlink()

    assert _sweep(session).deleted == []
    assert "fix/thing" in caplog.text


def test_git_gc_does_not_restart_a_branchs_idle_clock(session, repo):
    # git dates a reflog entry by the committer date, so the whole branch is old.
    long_ago = f"@{int(time.time() - LATER)} +0000"
    with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": long_ago}):
        _branch(repo, "fix/thing")
    log = repo / ".git/logs/refs/heads/fix/thing"
    os.utime(log, (0, 0))

    git(repo, "gc", "-q")

    assert log.stat().st_mtime > 0, "gc no longer rewrites the reflog; this pins nothing"
    assert _sweep(session, after=0).deleted == ["proj:fix/thing"]


@pytest.mark.parametrize("name", ["integration/x", "publish/integration/x", "backup/x", "master"])
def test_a_protected_name_is_kept(session, repo, name):
    _branch(repo, name)

    assert _sweep(session).deleted == []
    assert _has(repo, name)


def test_a_checked_out_branch_is_kept(session, repo):
    _branch(repo, "fix/thing")
    git(repo, "worktree", "add", "-q", str(repo.parent / "tree"), "fix/thing")

    report = _sweep(session)

    assert (report.deleted, report.failed) == ([], [])
    assert _has(repo, "fix/thing")


def test_a_branch_a_worktree_row_names_is_left_to_the_sweep_that_owns_it(workspace, repo):
    session, ws = workspace
    _branch(repo, "fix/thing")
    ticket = make_ticket(session, workspace_id=ws.id, state=TicketState.BLOCKED)
    run = make_agent_run(session, workspace_id=ws.id)
    session.add(
        Worktree(
            workspace_id=ws.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path="/gone",
            branch="fix/thing",
            state=WorktreeState.CLEANUP,
        )
    )
    session.commit()

    assert _sweep(session).deleted == []
    assert _has(repo, "fix/thing")


def test_a_branch_with_an_open_pull_request_is_kept(session, repo, open_prs):
    _branch(repo, "fix/thing")
    _branch(repo, "fix/other")
    _add_origin(repo)
    open_prs.return_value = PullRequestListing(
        PrListingState.COMPLETE, [mock.Mock(head="fix/thing", branch="fix/thing")], 1
    )

    assert _sweep(session).deleted == ["proj:fix/other"]
    assert _has(repo, "fix/thing")


@pytest.mark.parametrize("answer", ["error", "incomplete"])
def test_when_github_does_not_say_every_branch_is_kept(session, repo, open_prs, answer):
    _branch(repo, "fix/thing")
    _add_origin(repo)
    if answer == "error":
        open_prs.side_effect = GitHubReadError("no network")
    else:
        open_prs.return_value = PullRequestListing(PrListingState.INCOMPLETE, [], 200)

    report = _sweep(session)

    assert (report.deleted, report.unreadable) == ([], ["proj"])
    assert _has(repo, "fix/thing")


def test_work_the_remote_base_holds_counts_though_the_local_base_is_behind(session, repo):
    _branch(repo, "fix/thing")
    _add_origin(repo)
    git(repo, "reset", "-q", "--hard", "HEAD~1")

    assert _sweep(session).deleted == ["proj:fix/thing"]


def test_a_refused_deletion_is_reported_and_logged(session, repo, caplog):
    _branch(repo, "fix/thing")
    with mock.patch.object(
        landed_branch_sweep, "delete_branch", side_effect=ValueError("holds a landing")
    ):
        report = _sweep(session)

    assert (report.deleted, report.failed) == ([], ["proj:fix/thing"])
    assert "holds a landing" in caplog.text
