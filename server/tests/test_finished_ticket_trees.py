"""A finished ticket's worktree goes once its work is on base, and one holding work off base is reported.

lg-worktrees-branches-3058. Against a real git fixture: a squash merge, a
commit base has not seen, and a dirty tree are each built in git, never by
writing a sha into a column.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import (
    RunStatus,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.finished_ticket_trees import (
    finished_trees_holding_unlanded_work,
    finished_trees_the_sweep_would_remove,
    release_finished_trees,
)
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from sqlmodel import Session, select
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
    """A ticket whose tree holds one commit, its run finished, as a closed ticket's would be."""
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
    """Closed with no landing recorded, as a hand close or a PR's `Ticket:` line leaves it."""
    ticket.state = state
    ticket.resolved_at = utcnow()
    session.add(ticket)
    session.commit()


def _squash_onto_main(repo: Path, branch: str) -> None:
    git(repo, "merge", "-q", "--squash", branch)
    git(repo, "commit", "-q", "-m", f"squash {branch}")


def _row(session, ticket) -> Worktree:
    return session.exec(select(Worktree).where(Worktree.ticket_id == ticket.id)).one()


def test_a_closed_ticket_whose_work_was_squashed_onto_base_has_its_tree_released(
    session, workspace, repo
):
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket)

    violations = finished_trees_the_sweep_would_remove(session)
    assert [v.ticket_id for v in violations] == [ticket.id]
    assert finished_trees_holding_unlanded_work(session) == []

    assert release_finished_trees(session, violations) == 1
    session.refresh(_row(session, ticket))
    assert not tree.exists()
    assert _row(session, ticket).state is WorktreeState.CLEANUP
    assert finished_trees_the_sweep_would_remove(session) == []


@pytest.mark.parametrize("state", [TicketState.DONE, TicketState.WONT_DO])
def test_a_closed_ticket_whose_tree_holds_work_off_base_is_reported_and_kept(
    session, workspace, state
):
    ticket, tree, _run = _committed_tree(session, workspace)
    _close(session, ticket, state)

    assert finished_trees_the_sweep_would_remove(session) == []
    reported = finished_trees_holding_unlanded_work(session)
    assert [v.ticket_id for v in reported] == [ticket.id]
    assert ticket.external_id in reported[0].detail
    assert tree.is_dir()


def test_a_landed_tree_with_uncommitted_work_is_neither_released_nor_reported_as_unlanded(
    session, workspace, repo
):
    """Dirt is `landed_work_is_committed`'s finding; releasing would destroy it."""
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket)
    (tree / "scratch.txt").write_text("not committed anywhere\n")

    assert finished_trees_the_sweep_would_remove(session) == []
    assert finished_trees_holding_unlanded_work(session) == []
    assert tree.is_dir()


def test_an_open_ticket_whose_work_is_on_base_is_left_alone(session, workspace, repo):
    ticket, tree, _run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)

    assert finished_trees_the_sweep_would_remove(session) == []
    assert finished_trees_holding_unlanded_work(session) == []
    assert tree.is_dir()


def test_a_closed_ticket_something_is_still_running_on_is_left_for_the_next_boot(
    session, workspace, repo
):
    """A ticket's state is derived and has been wrong; a live run outranks it."""
    ticket, tree, run = _committed_tree(session, workspace)
    _squash_onto_main(repo, ticket.branch)
    _close(session, ticket)
    run.status = RunStatus.RUNNING
    session.add(run)
    session.commit()

    assert finished_trees_the_sweep_would_remove(session) == []
    assert release_finished_trees(session, []) == 0
    assert tree.is_dir()


def test_the_repair_releases_only_the_trees_it_was_handed(session, workspace, repo):
    first, first_tree, _ = _committed_tree(session, workspace, "LG-1")
    second, second_tree, _ = _committed_tree(session, workspace, "LG-2")
    for ticket in (first, second):
        _squash_onto_main(repo, ticket.branch)
        _close(session, ticket)
    only_first = [
        v for v in finished_trees_the_sweep_would_remove(session) if v.ticket_id == first.id
    ]

    assert release_finished_trees(session, only_first) == 1
    assert not first_tree.exists()
    assert second_tree.is_dir()
