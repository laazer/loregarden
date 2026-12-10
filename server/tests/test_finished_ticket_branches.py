"""A finished ticket's local branch goes once its work is on base, and only then.

lg-ticket-branches-3075. Against a real git fixture: the squash, the commit
base has not seen and the live checkout are each built in git.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from loregarden.models.domain import RunStatus, TicketState, Workspace, Worktree, WorktreeState
from loregarden.models.domain.enums import utcnow
from loregarden.services.finished_ticket_branches import (
    delete_landed_finished_branches,
    finished_branches_already_landed,
)
from loregarden.services.finished_ticket_trees import (
    finished_trees_the_sweep_would_remove,
    release_finished_trees,
)
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo, make_run
from tests.worktree_helpers import make_ticket_on_id_branch as _ticket


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _committed_tree(session, workspace, external_id="LG-1"):
    ticket = _ticket(session, workspace, external_id=external_id)
    run = make_run(session, workspace, ticket, f"run-{external_id}")
    tree = resolve_execution_root(session, run, ticket, workspace)
    (tree / f"{external_id.lower()}.txt").write_text(f"{external_id}'s work\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", f"work for {external_id}")
    run.status = RunStatus.SUCCEEDED
    session.add(run)
    session.commit()
    return ticket, tree, run


def _close(session, ticket, state=TicketState.DONE):
    ticket.state = state
    ticket.resolved_at = utcnow()
    session.add(ticket)
    session.commit()


def _squash_onto_main(repo: Path, branch: str) -> None:
    git(repo, "merge", "-q", "--squash", branch)
    git(repo, "commit", "-q", "-m", f"squash {branch}")


def _release_trees(session) -> None:
    assert release_finished_trees(session, finished_trees_the_sweep_would_remove(session)) == 1


def _has_branch(repo: Path, branch: str) -> bool:
    return bool(git(repo, "branch", "--list", branch).stdout.strip())


def test_a_finished_tickets_squashed_branch_is_deleted_once_its_tree_is_gone(
    session, workspace, repo
):
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket, TicketState.WONT_DO)
    _release_trees(session)
    assert not tree.exists()
    assert _has_branch(repo, ticket.branch)

    violations = finished_branches_already_landed(session)
    assert [v.ticket_id for v in violations] == [ticket.id]
    assert ticket.branch in violations[0].detail

    assert delete_landed_finished_branches(session, violations) == 1
    assert not _has_branch(repo, ticket.branch)
    assert finished_branches_already_landed(session) == []


def test_a_branch_holding_a_commit_base_has_not_seen_is_kept(session, workspace, repo):
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    (tree / "later.txt").write_text("after the squash\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "after the squash")
    _close(session, ticket)
    git(repo, "worktree", "remove", "--force", str(tree))

    assert finished_branches_already_landed(session) == []
    assert _has_branch(repo, ticket.branch)


def test_a_branch_base_changed_differently_is_kept(session, workspace, repo):
    ticket, tree, _run = _committed_tree(session, workspace)
    (repo / "lg-1.txt").write_text("base's own version\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base writes the same file")
    _close(session, ticket)
    git(repo, "worktree", "remove", "--force", str(tree))

    assert finished_branches_already_landed(session) == []


def test_a_landed_branch_a_checkout_still_uses_is_kept(session, workspace, repo):
    """Deleting it would make `checkouts_keep_their_branch` true; the tree goes first."""
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket)

    assert tree.is_dir()
    assert finished_branches_already_landed(session) == []


def test_an_open_tickets_landed_branch_is_kept(session, workspace, repo):
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    git(repo, "worktree", "remove", "--force", str(tree))

    assert finished_branches_already_landed(session) == []


def test_a_landed_branch_whose_ticket_has_a_running_run_is_kept(session, workspace, repo):
    ticket, tree, run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket)
    git(repo, "worktree", "remove", "--force", str(tree))
    run.status = RunStatus.RUNNING
    session.add(run)
    session.commit()

    assert finished_branches_already_landed(session) == []


def test_a_landed_branch_another_open_tickets_row_records_is_kept(session, workspace, repo):
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket)
    git(repo, "worktree", "remove", "--force", str(tree))
    other = _ticket(session, workspace, external_id="LG-2")
    other_run = make_run(session, workspace, other, "run-LG-2")
    other_run.status = RunStatus.SUCCEEDED
    session.add(other_run)
    session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=other_run.id,
            ticket_id=other.id,
            branch=ticket.branch,
            parent_branch="main",
            worktree_path=str(repo.parent / "gone"),
            state=WorktreeState.CLEANUP,
            # Older than the closed ticket's row, so "the newest row decides" would miss it.
            created_at=utcnow() - timedelta(days=1),
        )
    )
    session.commit()

    assert finished_branches_already_landed(session) == []


def test_the_repair_reads_the_branch_again_and_keeps_one_that_moved(session, workspace, repo):
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket)
    git(repo, "worktree", "remove", "--force", str(tree))
    violations = finished_branches_already_landed(session)
    assert len(violations) == 1

    git(repo, "checkout", "-q", ticket.branch)
    (repo / "late.txt").write_text("committed after the detector looked\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "late")
    git(repo, "checkout", "-q", "main")

    assert delete_landed_finished_branches(session, violations) == 0
    assert _has_branch(repo, ticket.branch)
