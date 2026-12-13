"""Loregarden's reload sentinel never rides a commit in another workspace (lg-milestone-that-2860).

lmkr-execution-leaves-13's repair agent touched `server/.self-improve-restart` in
loremaker, and the stage-end commit landed it (4e2b9410).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services import own_tree_files
from loregarden.services.git.git_automation import PublishSubject, _commit
from loregarden.services.git.git_automation_config import serialize_override
from loregarden.services.own_tree_files import excluding_own_files
from loregarden.services.reload_sentinel import RELOAD_SENTINEL
from loregarden.services.reload_sentinel_invariant import (
    RELOAD_SENTINEL_STAYS_IN_LOREGARDEN,
    branches_holding_the_sentinel,
)
from loregarden.services.runs.run_worktree_commit import commit_succeeded_run_worktree
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo

TICKET = "lmkr-sentinel-1"
SENTINEL = str(RELOAD_SENTINEL)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path):
    """A repository with a server/ tree that knows nothing of the sentinel, as loremaker."""
    repo = make_repo(tmp_path)
    (repo / "server").mkdir()
    (repo / "server" / "service.py").write_text("VALUE = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a service")
    ws = Workspace(slug="elsewhere", name="elsewhere", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="ticket")
def ticket_fixture(session, workspace):
    milestone = Ticket(
        external_id="lmkr-ms-1",
        workspace_id=workspace.id,
        title="Milestone",
        work_item_type=WorkItemType.MILESTONE,
    )
    session.add(milestone)
    session.commit()
    ticket = Ticket(
        external_id=TICKET,
        workspace_id=workspace.id,
        title="Repair the landing",
        parent_ticket_id=milestone.id,
        state=TicketState.IN_PROGRESS,
        branch=f"loregarden/{TICKET}",
        git_automation_json=serialize_override({"commit": True}),
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


@pytest.fixture(name="run")
def run_fixture(session, workspace, ticket):
    """A repair run that recorded the sentinel it touched beside its real edit."""
    run = AgentRun(
        run_code="r-repair",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="repair",
        status=RunStatus.SUCCEEDED,
        changed_paths_json=json.dumps(["server/service.py", SENTINEL]),
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, ticket, run):
    return resolve_execution_root(session, run, ticket, workspace)


def _committed(tree, ref: str = "HEAD") -> str:
    return git(tree, "ls-tree", "-r", "--name-only", ref).stdout


def _touch_sentinel(tree) -> None:
    """What run_565410 did. Premise checked: git sees it."""
    (tree / SENTINEL).touch()
    assert f"?? {SENTINEL}" in git(tree, "status", "--porcelain", "-uall").stdout


def test_the_stage_end_commit_leaves_a_touched_sentinel_out(session, ticket, run, tree):
    _touch_sentinel(tree)
    (tree / "server" / "service.py").write_text("VALUE = 2\n")

    result = commit_succeeded_run_worktree(session, ticket, run)

    assert result.committed and result.paths == ("server/service.py",), result
    assert SENTINEL not in _committed(tree)


def test_the_whole_tree_commit_leaves_a_touched_sentinel_out(tree):
    _touch_sentinel(tree)
    (tree / "server" / "new_module.py").write_text("VALUE = 2\n")
    subject = PublishSubject(branch="", commit_message="work", pr_title="", pr_body="")

    assert _commit(tree, subject).ok

    committed = _committed(tree)
    assert "server/new_module.py" in committed
    assert SENTINEL not in committed


def test_removing_a_committed_sentinel_is_still_committed(tree):
    """The repair 1e38206c made by hand: a branch already holding one can drop it."""
    _touch_sentinel(tree)
    git(tree, "add", "-f", SENTINEL)
    git(tree, "commit", "-q", "-m", "a sweep that took it")
    (tree / SENTINEL).unlink()
    subject = PublishSubject(branch="", commit_message="drop it", pr_title="", pr_body="")

    assert _commit(tree, subject).ok

    assert SENTINEL not in _committed(tree)


def test_a_repository_that_ignores_it_changes_no_command(tree):
    """Loregarden's own: `.gitignore` names the sentinel, so git reports nothing."""
    (tree / ".gitignore").write_text(f"{SENTINEL}\n")
    git(tree, "add", ".gitignore")
    git(tree, "commit", "-q", "-m", "ignore it")
    (tree / SENTINEL).touch()

    assert excluding_own_files(tree) == []


def test_no_sentinel_costs_no_git_call(tree):
    with mock.patch.object(own_tree_files, "run_git") as run_git:
        assert own_tree_files._own_reload_sentinel(tree) == frozenset()
    run_git.assert_not_called()


# ---- re-entry: the shipping branches --------------------------------------------


def _land_sentinel_on(repo, branch: str) -> None:
    git(repo, "checkout", "-q", "-b", branch)
    (Path(repo) / SENTINEL).touch()
    git(repo, "add", "-f", SENTINEL)
    git(repo, "commit", "-q", "-m", "landed by a sweep")
    git(repo, "checkout", "-q", "-")


def test_an_integration_branch_holding_it_is_reported(session, workspace):
    repo = workspace.repo_path
    _land_sentinel_on(repo, "integration/lmkr-ms-1")
    _land_sentinel_on(repo, "loregarden/finished-ticket")

    assert branches_holding_the_sentinel(repo) == ["integration/lmkr-ms-1"]
    details = [v.detail for v in RELOAD_SENTINEL_STAYS_IN_LOREGARDEN.detect(session)]
    assert any("elsewhere" in d and "integration/lmkr-ms-1" in d for d in details), details


def test_loregarden_itself_is_not_checked(session, workspace):
    _land_sentinel_on(workspace.repo_path, "integration/lmkr-ms-1")
    workspace.slug = "loregarden"
    session.add(workspace)
    session.commit()

    violations = RELOAD_SENTINEL_STAYS_IN_LOREGARDEN.detect(session)

    assert all(not v.subject_id.startswith(workspace.id) for v in violations)


def test_clean_branches_report_nothing(workspace):
    git(workspace.repo_path, "branch", "integration/lmkr-ms-1")

    assert branches_holding_the_sentinel(workspace.repo_path) == []
