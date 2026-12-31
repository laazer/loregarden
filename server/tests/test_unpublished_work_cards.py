"""Finished work in a workspace that never publishes says so in the inbox.

blobert, lore-eden and tinkercg each ran on `default.yaml`, which pushes nothing,
until someone went looking for work their boards called done.
"""

from __future__ import annotations

import shutil
from datetime import timedelta
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import Approval, ApprovalStatus, TicketState, utcnow
from loregarden.services import unpublished_work, unpublished_work_sweep
from loregarden.services.git.git_automation_config import enabled_steps, resolve_git_automation
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration import ApprovalService
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.publish_tree import tree_chain
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.unpublished_work import card_title
from loregarden.services.unpublished_work_sweep import UNPUBLISHED_WORK_IS_CARDED
from sqlmodel import Session, select
from tests.tree_publish_helpers import (
    FULL_CHAIN,
    clear_process_state,
    landed_tree,
    make_workspace,
    repo_with_remote,
    squash_onto_remote_main,
)
from tests.worktree_helpers import commit_on, git, make_tree_ticket

#: A ticket override that changes nothing the workspace does not already say.
NO_OVERRIDE = {"commit": False}


@pytest.fixture(autouse=True)
def _fresh_process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="profiles", autouse=True)
def profiles_fixture(tmp_path, monkeypatch):
    """A writable profile directory holding only the shipped default."""
    root = tmp_path / "profiles"
    root.mkdir()
    shutil.copy(settings.repo_root / "agent_context/orchestration/default.yaml", root)
    monkeypatch.setattr("loregarden.services.orchestration_profile.orchestration_dir", lambda: root)
    return root


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "fresh")


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, repo):
    """A milestone in a workspace with no profile, whose one child is done."""
    return _finished_tree(session, workspace, repo, "ms")


@pytest.fixture(name="published")
def published_fixture(monkeypatch):
    """The roots whose publish was started, without running one."""
    started: list[str] = []
    monkeypatch.setattr(
        unpublished_work,
        "schedule_tree_publish",
        lambda root_id, _workspace_id: started.append(root_id),
    )
    return started


def _finished_tree(session, workspace, repo, root_id, *, chain=NO_OVERRIDE):
    root, child, _ = landed_tree(
        session, workspace, repo, root_id=root_id, chain=chain, filename=f"{root_id}.txt"
    )
    child.state = TicketState.DONE
    session.add(child)
    session.commit()
    return root, child


def _sweep(session) -> None:
    run_invariant(session, UNPUBLISHED_WORK_IS_CARDED)
    session.expire_all()


def _cards(session, workspace, status=ApprovalStatus.PENDING) -> list[Approval]:
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.title == card_title(workspace), Approval.status == status
            )
        ).all()
    )


def _opens_prs(workspace) -> bool:
    return "open_pr" in enabled_steps(tree_chain(resolve_git_automation(workspace)))


def test_a_workspace_nobody_set_up_files_one_card_for_all_its_finished_work(
    session, workspace, repo, tree
):
    _, first = tree
    _, second = _finished_tree(session, workspace, repo, "other")

    _sweep(session)
    _sweep(session)

    [card] = _cards(session, workspace)
    assert "2 finished tickets" in card.impact
    assert first.external_id in card.impact and second.external_id in card.impact


def test_the_reconcile_pass_runs_it():
    assert UNPUBLISHED_WORK_IS_CARDED.name in [step.name for step in PERIODIC_STEPS]


def test_a_finished_ticket_with_no_milestone_counts(session, workspace, repo):
    ticket = make_tree_ticket(session, workspace, "alone")
    git(repo, "branch", ticket.branch, "main")
    commit_on(repo, ticket.branch, "alone.txt", "work\n")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    _sweep(session)

    [card] = _cards(session, workspace)
    assert "alone" in card.impact


def test_unfinished_work_files_none(session, workspace, repo):
    landed_tree(session, workspace, repo, chain=NO_OVERRIDE)

    _sweep(session)

    assert _cards(session, workspace) == []


def test_a_ticket_that_opens_its_own_pr_files_none(session, workspace, repo):
    _finished_tree(session, workspace, repo, "ms", chain=FULL_CHAIN)

    _sweep(session)

    assert _cards(session, workspace) == []


def test_approving_turns_publishing_on_and_publishes_everything_waiting(
    session, workspace, repo, tree, published
):
    root, _ = tree
    other, _ = _finished_tree(session, workspace, repo, "other")
    _sweep(session)
    [card] = _cards(session, workspace)

    ApprovalService(session).resolve(card.id, approved=True)
    _sweep(session)

    assert _opens_prs(workspace)
    assert "auto_merge" not in enabled_steps(tree_chain(resolve_git_automation(workspace)))
    assert sorted(published) == sorted([root.id, other.id])
    assert _cards(session, workspace) == []


def test_approving_keeps_the_gates_the_default_profile_ran(session, workspace, tree, published):
    """The workspace's new file replaces the default whole, so it must start from it."""
    before = resolve_orchestration_profile(workspace)
    assert before.gates.enabled and before.gates.commands
    _sweep(session)
    [card] = _cards(session, workspace)

    ApprovalService(session).resolve(card.id, approved=True)

    after = resolve_orchestration_profile(workspace)
    assert after.slug == workspace.slug
    assert after.gates == before.gates
    assert after.driver == before.driver


def test_approving_without_a_remote_changes_nothing_and_says_why(
    session, workspace, repo, tree, profiles, published
):
    _sweep(session)
    [card] = _cards(session, workspace)
    git(repo, "remote", "remove", "origin")

    with pytest.raises(ValueError, match="no `origin` remote"):
        ApprovalService(session).resolve(card.id, approved=True)

    assert [c.id for c in _cards(session, workspace)] == [card.id]
    assert not (profiles / "fresh.yaml").exists()
    assert published == []


def test_rejecting_leaves_it_local_and_asks_again_only_about_another_branch(
    session, workspace, repo, tree, published
):
    _sweep(session)
    [card] = _cards(session, workspace)

    ApprovalService(session).resolve(card.id, approved=False)
    _sweep(session)
    assert _cards(session, workspace) == []
    assert not _opens_prs(workspace) and published == []

    _finished_tree(session, workspace, repo, "other")
    _sweep(session)

    [again] = _cards(session, workspace)
    assert again.id != card.id


def test_an_ignored_card_comes_back_after_three_days(session, workspace, tree):
    _sweep(session)
    [card] = _cards(session, workspace)
    ApprovalService(session).ignore(card.id, reason="later")
    _sweep(session)
    assert _cards(session, workspace) == []

    card.resolved_at = utcnow() - timedelta(days=3.1)
    session.add(card)
    session.commit()
    _sweep(session)

    assert len(_cards(session, workspace)) == 1


def test_more_finished_work_refreshes_the_open_card(session, workspace, repo, tree):
    _sweep(session)
    [card] = _cards(session, workspace)

    _finished_tree(session, workspace, repo, "other")
    _sweep(session)

    [same] = _cards(session, workspace)
    assert same.id == card.id
    assert "other-c1" in same.impact


def test_work_merged_by_hand_closes_the_card(session, workspace, repo, tree):
    _sweep(session)
    squash_onto_remote_main(repo, "ms.txt")
    clear_process_state()

    _sweep(session)

    assert _cards(session, workspace) == []
    [closed] = _cards(session, workspace, ApprovalStatus.APPROVED)
    assert closed.resolved_by == unpublished_work_sweep.RESOLVED_BY_SWEEP


def test_a_workspace_git_cannot_read_keeps_its_card(session, workspace, tree):
    _sweep(session)

    with mock.patch.object(unpublished_work, "holder", side_effect=RuntimeError("git failed")):
        _sweep(session)

    assert len(_cards(session, workspace)) == 1
