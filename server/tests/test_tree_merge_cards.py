"""A published tree whose PR only a person will merge says so in the inbox.

On 2026-12-31 six done loremaker tickets sat in two open PRs: the workspace left
the merge step off, so nothing queued them, and nothing told anyone to.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    MergeQueueEntry,
    MergeQueueState,
    MergeQueueStopReason,
    TicketState,
    utcnow,
)
from loregarden.services import merge_queue_requests, tree_merge_sweep
from loregarden.services.git import git_automation
from loregarden.services.invariants import run_invariant
from loregarden.services.land_ticket import land_ticket
from loregarden.services.merge_queue_github import GitHubReadError
from loregarden.services.merge_queue_reports import file_stopped_card
from loregarden.services.orchestration import ApprovalService
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.tree_merge_cards import card_title
from loregarden.services.tree_merge_sweep import TREES_WAITING_FOR_A_MERGE_ARE_CARDED
from loregarden.services.tree_publish_scheduler import publish_and_settle
from sqlmodel import Session, select
from tests.tree_publish_helpers import (
    FULL_CHAIN,
    PR,
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    refuse_publish_pushes,
    repo_with_remote,
    squash_onto_remote_main,
)
from tests.worktree_helpers import commit_on, git, make_tree_ticket

BY_HAND = {"commit": True, "push": True, "tree_open_pr": True, "tree_auto_merge": False}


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
    return make_workspace(session, repo, "merge-cards")


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, repo):
    """A milestone whose one child is done, its work published in an open PR."""
    root, child, target = landed_tree(session, workspace, repo, chain=BY_HAND)
    child.state = TicketState.DONE
    session.add(child)
    session.commit()
    _publish(session, root, workspace)
    return root, child, target


def _publish(session, root, workspace):
    with mock.patch.object(git_automation, "_gh", fake_gh()):
        return publish_and_settle(session, root, workspace)


def _sweep(session) -> None:
    run_invariant(session, TREES_WAITING_FOR_A_MERGE_ARE_CARDED)
    session.expire_all()


def _cards(session, root, status=ApprovalStatus.PENDING) -> list[Approval]:
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.title == card_title(root),
                Approval.status == status,
            )
        ).all()
    )


def _land_more(session, workspace, repo, root, target) -> None:
    second = make_tree_ticket(session, workspace, "ms-c2", parent=root)
    git(repo, "branch", second.branch, target)
    commit_on(repo, second.branch, "c2.txt", "more work\n")
    assert land_ticket(session, second, workspace).ok
    second.state = TicketState.DONE
    session.add(second)
    session.commit()
    assert _publish(session, root, workspace).ok
    session.refresh(root)


class _GitHub:
    """What `enqueue_ticket` asks GitHub: the tree's open PR, and its head."""

    def __init__(self, root, *, found=True, fails=False):
        self._root, self._found, self._fails = root, found, fails

    def __call__(self, repo_root):
        return self

    def open_pull_request(self, head_branch):
        if self._fails:
            raise GitHubReadError("GitHub did not answer")
        return (7, PR) if self._found else None

    def read_pull_request(self, number):
        return mock.Mock(head_sha="f" * 40)


def _approve(session, card, github, *, approved=True):
    with mock.patch.object(merge_queue_requests, "GhQueueGitHub", github):
        return ApprovalService(session).resolve(card.id, approved=approved)


def test_a_pr_only_a_person_will_merge_files_one_card_naming_the_finished_tickets(session, tree):
    root, child, _ = tree

    _sweep(session)
    _sweep(session)

    [card] = _cards(session, root)
    assert child.external_id in card.impact
    assert "`main`" in card.impact
    assert root.landed_sha in card.tool_input_json


def test_the_reconcile_pass_runs_it():
    scheduled = [step.name for step in PERIODIC_STEPS]
    assert TREES_WAITING_FOR_A_MERGE_ARE_CARDED.name in scheduled


def test_a_publish_that_queues_its_own_pr_files_none(session, workspace, repo):
    root, _, _ = landed_tree(session, workspace, repo, chain=FULL_CHAIN)
    assert _publish(session, root, workspace).ok
    assert len(session.exec(select(MergeQueueEntry)).all()) == 1

    _sweep(session)

    assert _cards(session, root) == []


def test_turning_the_merge_step_on_keeps_the_card_of_a_pr_already_open(session, tree):
    """Its tip is published, so no later publish queues it: only the card will."""
    root, _, _ = tree
    _sweep(session)
    [card] = _cards(session, root)
    root.git_automation_json = json.dumps(FULL_CHAIN)
    session.add(root)
    session.commit()

    _sweep(session)

    assert [c.id for c in _cards(session, root)] == [card.id]


def test_approving_queues_the_pr_and_the_card_stays_closed(session, tree):
    root, _, _ = tree
    _sweep(session)
    [card] = _cards(session, root)

    _approve(session, card, _GitHub(root))
    _sweep(session)

    [entry] = session.exec(select(MergeQueueEntry)).all()
    assert (entry.ticket_id, entry.pr_number, entry.head_sha) == (root.id, 7, root.landed_sha)
    assert _cards(session, root) == []


@pytest.mark.parametrize(
    ("answers", "says"),
    [({"found": False}, "no open pull request"), ({"fails": True}, "did not answer")],
)
def test_a_pr_the_queue_cannot_take_leaves_the_card_open_and_says_why(session, tree, answers, says):
    root, _, _ = tree
    _sweep(session)
    [card] = _cards(session, root)

    with pytest.raises(ValueError, match=says):
        _approve(session, card, _GitHub(root, **answers))

    assert [c.id for c in _cards(session, root)] == [card.id]
    assert session.exec(select(MergeQueueEntry)).all() == []


def test_rejecting_queues_nothing_and_asks_again_only_when_more_work_lands(
    session, workspace, repo, tree
):
    root, _, target = tree
    _sweep(session)
    [card] = _cards(session, root)

    _approve(session, card, _GitHub(root), approved=False)
    _sweep(session)
    assert _cards(session, root) == []
    assert session.exec(select(MergeQueueEntry)).all() == []

    _land_more(session, workspace, repo, root, target)
    _sweep(session)

    [again] = _cards(session, root)
    assert again.id != card.id
    assert "2 finished tickets" in again.impact


def _ignore(session, card, *, days_ago: float = 0) -> None:
    ApprovalService(session).ignore(card.id, reason="later")
    card.resolved_at = utcnow() - timedelta(days=days_ago)
    session.add(card)
    session.commit()


def test_an_ignored_card_comes_back_after_three_days_and_can_be_put_off_again(session, tree):
    root, _, _ = tree
    _sweep(session)
    [card] = _cards(session, root)
    assert "**Ignore** asks again in 3 days" in card.impact

    _ignore(session, card, days_ago=2.9)
    _sweep(session)
    assert _cards(session, root) == []

    card.resolved_at = utcnow() - timedelta(days=3.1)
    session.add(card)
    session.commit()
    _sweep(session)
    [again] = _cards(session, root)

    _ignore(session, again)
    _sweep(session)
    assert _cards(session, root) == []


def test_a_rejected_card_stays_away_however_long_ago(session, tree):
    root, _, _ = tree
    _sweep(session)
    [card] = _cards(session, root)
    _approve(session, card, _GitHub(root), approved=False)
    card.resolved_at = utcnow() - timedelta(days=30)
    session.add(card)
    session.commit()

    _sweep(session)

    assert _cards(session, root) == []


@pytest.mark.parametrize(("days_ago", "waits"), [(None, 0), (2.9, 0), (3.1, 1)])
def test_a_stopped_pr_whose_card_was_ignored_is_asked_about_again(session, tree, days_ago, waits):
    """Ignoring a stop closed the only card that named the PR, and nothing raised another."""
    root, _, _ = tree
    entry = MergeQueueEntry(
        workspace_id=root.workspace_id,
        ticket_id=root.id,
        pr_number=7,
        head_sha=root.landed_sha,
        position=1,
        state=MergeQueueState.FAILED,
        detail="check(s) failed: Godot",
    )
    session.add(entry)
    session.commit()
    stop = file_stopped_card(session, entry, MergeQueueStopReason.CHECKS_FAILED)
    if days_ago is not None:
        _ignore(session, stop, days_ago=days_ago)

    _sweep(session)

    cards = _cards(session, root)
    assert len(cards) == waits
    assert all("it stopped: check(s) failed: Godot" in card.impact for card in cards)
    if cards:
        _approve(session, cards[0], _GitHub(root))
        _sweep(session)
        assert _cards(session, root) == [], "approving queues the stopped PR again"


def test_more_work_refreshes_the_open_card_rather_than_filing_another(
    session, workspace, repo, tree
):
    root, _, target = tree
    _sweep(session)
    [card] = _cards(session, root)

    _land_more(session, workspace, repo, root, target)
    _sweep(session)

    [same] = _cards(session, root)
    assert same.id == card.id
    assert "ms-c2" in same.impact
    assert root.landed_sha in same.tool_input_json


def test_a_pr_merged_on_github_closes_the_card(session, repo, tree):
    root, _, _ = tree
    _sweep(session)
    squash_onto_remote_main(repo)
    clear_process_state()

    _sweep(session)

    assert _cards(session, root) == []
    [closed] = _cards(session, root, ApprovalStatus.APPROVED)
    assert closed.resolved_by == tree_merge_sweep.RESOLVED_BY_SWEEP


def test_a_tree_git_cannot_read_keeps_its_card(session, tree):
    root, _, _ = tree
    _sweep(session)

    with mock.patch.object(tree_merge_sweep, "holder", side_effect=RuntimeError("git failed")):
        _sweep(session)

    assert len(_cards(session, root)) == 1


@pytest.mark.parametrize(
    ("state", "waits"),
    [
        (MergeQueueState.TESTING, 0),
        (MergeQueueState.FAILED, 0),
        (MergeQueueState.WITHDRAWN, 1),
    ],
)
def test_a_card_stands_only_while_the_queue_does_not_hold_the_tip(session, tree, state, waits):
    """A stopped entry files its own card; a withdrawn one hands the merge back."""
    root, _, _ = tree
    session.add(
        MergeQueueEntry(
            workspace_id=root.workspace_id,
            ticket_id=root.id,
            pr_number=7,
            head_sha=root.landed_sha,
            position=1,
            state=state,
        )
    )
    session.commit()

    _sweep(session)

    assert len(_cards(session, root)) == waits


def _move_the_branch_on(repo, target) -> str:
    """A commit the tree's branch took after its last recorded publish."""
    commit_on(repo, target, "later.txt", "a refresh from main\n")
    return git(repo, "rev-parse", target).stdout.strip()


def _queued_at(session, root, head, state) -> None:
    session.add(
        MergeQueueEntry(
            workspace_id=root.workspace_id,
            ticket_id=root.id,
            pr_number=7,
            source_branch=root.landed_branch,
            head_sha=head,
            position=len(session.exec(select(MergeQueueEntry)).all()) + 1,
            state=state,
        )
    )
    session.commit()


@pytest.mark.parametrize("state", [MergeQueueState.MERGED, MergeQueueState.FAILED])
def test_a_pr_the_queue_took_at_a_later_tip_files_no_card(session, repo, tree, state):
    """PR #1699 merged a tip past `landed_sha`, and a card asked a person to merge it.
    The base does not hold the work here, so only the queue can say it is merged."""
    root, _, target = tree
    head = _move_the_branch_on(repo, target)
    assert head != root.landed_sha
    _queued_at(session, root, head, state)

    _sweep(session)

    assert _cards(session, root) == []


def test_a_merge_still_counts_after_a_later_entry_is_withdrawn(session, repo, tree):
    root, _, target = tree
    _queued_at(session, root, _move_the_branch_on(repo, target), MergeQueueState.MERGED)
    _queued_at(session, root, root.landed_sha, MergeQueueState.WITHDRAWN)

    _sweep(session)

    assert _cards(session, root) == []


def test_work_landed_after_the_merged_tip_still_gets_its_card(session, workspace, repo, tree):
    root, _, target = tree
    _queued_at(session, root, root.landed_sha, MergeQueueState.MERGED)
    _land_more(session, workspace, repo, root, target)

    _sweep(session)

    assert len(_cards(session, root)) == 1


def test_a_failed_publish_has_its_own_card_not_this_one(session, workspace, repo):
    root, _, _ = landed_tree(session, workspace, repo, chain=BY_HAND)
    refuse_publish_pushes(repo)
    _publish(session, root, workspace)

    _sweep(session)

    assert _cards(session, root) == []
