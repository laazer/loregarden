"""The idle worktree sweep: which linked worktrees it removes, and which it leaves.

Real repositories and real worktrees in `tmp_path`, as in `test_disk_usage`: the
sweep shells out to git, and a mocked git would only prove the mock. Whether a
given tree is *safe* is `disk_usage.safety`'s question and is pinned there; these
tests pin what the sweep adds: idleness, locks, the removal itself and its record.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    DiskCleanupEvent,
    DiskCleanupMethod,
    DiskCleanupOutcome,
    TicketState,
    Worktree,
    WorktreeState,
)
from loregarden.services import worktree_sweep
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.worktree_sweep import (
    last_activity,
    start_worktree_sweep_loop,
    sweep_idle_worktrees,
)
from sqlmodel import Session, select
from tests.factories import make_agent_run, make_ticket, make_workspace

#: Four days on: past the 72-hour window for a tree made just now.
LATER = 4 * 24 * 3600


def _git(cwd: Path, *args: str) -> str:
    return run_git(list(args), cwd=str(cwd), check=True, capture_output=True, text=True).stdout


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    repo = tmp_path / "ws" / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text("node_modules/\n.env\n")
    (repo / "app.py").write_text("print(1)\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo.resolve()


@pytest.fixture(name="tree")
def tree_fixture(repo) -> Path:
    """A clean linked worktree on its own branch, with an installed dependency."""
    path = repo.parent / ".worktrees" / "scratch"
    _git(repo, "worktree", "add", "-q", "-b", "scratch", str(path))
    (path / "node_modules" / "pkg").mkdir(parents=True)
    (path / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1;\n")
    return path.resolve()


@pytest.fixture(name="session")
def session_fixture(isolated_db, repo):
    with Session(isolated_db) as session:
        make_workspace(session, slug="proj", repo_path=str(repo))
        yield session


@pytest.fixture(name="no_processes", autouse=True)
def no_processes_fixture():
    with mock.patch(
        "loregarden.services.disk_usage.safety.list_process_cwds", return_value=[]
    ) as cwds:
        yield cwds


def _sweep(session: Session, after: float = LATER) -> worktree_sweep.SweepReport:
    return sweep_idle_worktrees(session, now=time.time() + after, idle_hours=72)


def test_an_idle_clean_tree_is_removed_its_branch_kept_and_the_removal_recorded(
    session, repo, tree
):
    report = _sweep(session)

    assert report.removed == [str(tree)]
    assert not tree.exists()
    assert str(tree) not in _git(repo, "worktree", "list")
    assert "scratch" in _git(repo, "branch", "--list", "scratch")
    event = session.exec(select(DiskCleanupEvent)).one()
    assert (event.path, event.method, event.outcome) == (
        str(tree),
        DiskCleanupMethod.REMOVE_WORKTREE,
        DiskCleanupOutcome.DELETED,
    )
    assert "branch scratch keeps every commit" in event.detail
    assert event.size_bytes > 0


def test_a_tree_touched_inside_the_window_is_not_asked_about(session, tree):
    report = _sweep(session, after=71 * 3600)

    assert report.removed == []
    assert report.recent == 1
    assert tree.exists()
    assert session.exec(select(DiskCleanupEvent)).all() == []


def test_a_commit_in_the_tree_restarts_its_idle_clock(session, tree):
    old = time.time() - LATER
    os.utime(tree, (old, old))
    before = last_activity(tree)
    (tree / "more.py").write_text("x = 1\n")
    _git(tree, "add", ".")
    _git(tree, "commit", "-q", "-m", "more")

    assert before is not None
    assert last_activity(tree) > before


def test_a_locked_tree_is_kept(session, repo, tree):
    _git(repo, "worktree", "lock", str(tree))

    report = _sweep(session)

    assert report.removed == []
    assert report.kept == {"it is locked": 1}
    assert tree.exists()


def test_a_tree_the_safety_check_refuses_is_kept_with_its_reason(session, tree):
    (tree / "notes.txt").write_text("unsaved thoughts\n")

    report = _sweep(session)

    assert report.removed == []
    assert tree.exists()
    [reason] = report.kept
    assert "uncommitted or untracked" in reason


def test_a_tree_a_process_is_working_in_is_kept(session, tree, no_processes):
    no_processes.return_value = [("4242", "claude", tree)]

    report = _sweep(session)

    assert report.removed == []
    assert tree.exists()
    assert any("pid 4242" in reason for reason in report.kept)


def test_a_tree_an_unfinished_ticket_owns_is_kept(session, tree):
    ws_row = make_workspace(session, slug="other")
    ticket = make_ticket(session, workspace_id=ws_row.id, state=TicketState.IN_PROGRESS)
    run = make_agent_run(session, workspace_id=ws_row.id)
    session.add(
        Worktree(
            workspace_id=ws_row.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(tree),
            branch="scratch",
        )
    )
    session.commit()

    report = _sweep(session)

    assert report.removed == []
    assert tree.exists()
    assert any("unfinished ticket" in reason for reason in report.kept)


def test_a_finished_tickets_tree_is_removed_and_its_row_retired(session, tree):
    ws_row = make_workspace(session, slug="other")
    ticket = make_ticket(session, workspace_id=ws_row.id, state=TicketState.DONE)
    run = make_agent_run(session, workspace_id=ws_row.id)
    session.add(
        Worktree(
            workspace_id=ws_row.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(tree),
            branch="scratch",
        )
    )
    session.commit()

    report = _sweep(session)

    assert report.removed == [str(tree)]
    assert session.exec(select(Worktree)).one().state is WorktreeState.CLEANUP


def test_a_removal_git_refuses_is_recorded_as_failed_and_logged(session, tree, caplog):
    refused = mock.Mock(returncode=128, stderr="fatal: cannot remove it", stdout="")
    with mock.patch.object(worktree_sweep, "run_git", return_value=refused):
        report = _sweep(session)

    assert report.failed == [str(tree)]
    assert tree.exists()
    event = session.exec(select(DiskCleanupEvent)).one()
    assert event.outcome is DiskCleanupOutcome.FAILED
    assert "cannot remove it" in event.detail
    assert "Could not remove idle worktree" in caplog.text


def test_the_main_checkout_is_never_a_candidate(session, repo):
    report = _sweep(session)

    assert report.removed == []
    assert report.kept == {}
    assert repo.exists()


def test_a_zero_interval_starts_no_timer():
    assert start_worktree_sweep_loop(interval_seconds=0) is None


def test_a_change_made_after_the_safety_check_still_stops_the_removal(session, tree):
    """The window between asking and removing: git, not the check, has the last word."""
    real_assess = worktree_sweep.assess

    def then_someone_writes(context, path):
        verdict = real_assess(context, path)
        (tree / "written-meanwhile.txt").write_text("keep me\n")
        return verdict

    with mock.patch.object(worktree_sweep, "assess", side_effect=then_someone_writes):
        report = _sweep(session)

    assert report.failed == [str(tree)]
    assert (tree / "written-meanwhile.txt").read_text() == "keep me\n"
