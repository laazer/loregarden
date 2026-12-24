"""A done ticket says whether its landed work is on the base, squash publishes included.

`done` means the work landed, usually on the tree's integration branch; the base
gets it only when the tree publishes and its PR merges. 679 read done for three
weeks with its tests on an unpublished branch.
"""

from __future__ import annotations

import subprocess
from unittest import mock

import pytest
from loregarden.models.domain import Delivery, MergeQueueEntry, MergeQueueState
from loregarden.services.base_delivery import (
    _tree_holdings,
    base_shas,
    delivery_of,
    record_base_holdings,
)
from loregarden.services.git import git_automation
from loregarden.services.git.git_merge_noco import read_branch_tips
from loregarden.services.integration_branch_moves import mover
from loregarden.services.land_ticket import land_ticket
from loregarden.services.publish_tree import PublishOutcome
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.target_branch import _fast_forward_superseded
from loregarden.services.tree_publish_scheduler import publish_and_settle, report_publish_failure
from sqlmodel import Session
from tests.tree_publish_helpers import (
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    repo_with_remote,
    squash_onto_remote_main,
)
from tests.worktree_helpers import commit_on, git, make_tree_ticket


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
    return make_workspace(session, repo, "base-delivery")


def test_nothing_landed_says_so(session, workspace):
    ticket = make_tree_ticket(session, workspace, "solo")

    assert delivery_of(session, ticket).state is Delivery.NOT_LANDED


def test_a_landing_the_base_lacks_reads_not_on_the_base(session, workspace, repo):
    ms, child, branch = landed_tree(session, workspace, repo)

    assert record_base_holdings(session) == 0
    view = delivery_of(session, child)

    assert view.state is Delivery.LANDED_NOT_ON_BASE
    assert view.branch == branch
    assert (view.root_id, view.root_ref, view.base) == (ms.id, ms.external_id, "main")
    assert view.publish_card_id == ""


def test_the_roots_publish_card_is_named(session, workspace, repo):
    ms, child, branch = landed_tree(session, workspace, repo)
    card = report_publish_failure(
        session,
        ms,
        PublishOutcome(ok=False, branch=branch, detail="push denied", failed_step="push"),
    )

    view = delivery_of(session, child)

    assert view.publish_card_id == card.id
    assert "push denied" in view.publish_failure


def test_a_squash_merged_publish_is_recorded_for_every_ticket_in_the_tree(session, workspace, repo):
    """Ancestry cannot see a squash, and a child's own landing commit rarely can either."""
    ms, child, _ = landed_tree(session, workspace, repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        assert publish_and_settle(session, ms, workspace).ok
    squash_onto_remote_main(repo)

    assert record_base_holdings(session) == 2

    session.refresh(child)
    session.refresh(ms)
    assert child.on_base_sha and ms.on_base_sha
    assert delivery_of(session, child).state is Delivery.ON_BASE
    assert delivery_of(session, child).on_base_sha == child.on_base_sha


def test_a_child_landed_before_the_branch_was_reset_is_still_held(session, workspace, repo):
    """After the base holds the branch the next cut moves it to the base tip, and the
    child's landing is in the branch's history no more. The reset keeps the tip it
    left, so neither the record nor git's collection loses the child."""
    _, child, branch = landed_tree(session, workspace, repo)
    squash_onto_remote_main(repo)
    move = mover(session, workspace, writer="test.reset", why="reset to main", repo_root=repo)
    assert _fast_forward_superseded(
        repo, read_branch_tips(repo, branch, "main"), branch, "main", move=move
    )
    git(repo, "branch", "-D", child.branch)
    git(repo, "reflog", "expire", "--expire=now", "--all")
    git(repo, "gc", "-q", "--prune=now")
    assert git(repo, "rev-parse", branch).stdout == git(repo, "rev-parse", "main").stdout
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "merge-base", "--is-ancestor", child.landed_sha, branch)

    assert record_base_holdings(session) >= 1

    session.refresh(child)
    assert child.on_base_sha


def test_a_later_landing_reads_not_on_the_base_until_its_publish_merges(session, workspace, repo):
    ms, first, branch = landed_tree(session, workspace, repo)
    squash_onto_remote_main(repo)
    record_base_holdings(session)
    session.refresh(first)
    assert first.on_base_sha

    second = make_tree_ticket(session, workspace, "ms-c2", parent=ms)
    git(repo, "branch", second.branch, branch)
    commit_on(repo, second.branch, "c2.txt", "second\n")
    assert land_ticket(session, second, workspace).ok
    session.refresh(second)

    record_base_holdings(session)
    session.refresh(second)
    assert delivery_of(session, second).state is Delivery.LANDED_NOT_ON_BASE
    assert delivery_of(session, first).state is Delivery.ON_BASE, "recorded once, never re-asked"


def test_a_ticket_with_no_tree_is_asked_on_its_own(session, workspace, repo):
    ticket = make_tree_ticket(session, workspace, "solo")
    tip = commit_on(repo, "main", "solo.txt", "solo\n")
    git(repo, "push", "-q", "origin", "main")
    ticket.landed_branch = ticket.branch
    ticket.landed_sha = tip
    session.add(ticket)
    session.commit()

    assert record_base_holdings(session) == 1
    session.refresh(ticket)
    assert ticket.on_base_sha == tip


def test_it_is_a_reconcile_step():
    assert "record_base_holdings" in [step.name for step in PERIODIC_STEPS]


def _publish_and_settle_the_root_only(session, workspace, repo):
    """A squash publish as the base records it: the root settled, its child not.

    The cut's subject names the root alone and carries no `Ticket:` trailer, so
    the root is recorded by subject while `holder` can answer for neither it nor
    anything it carried — no ancestry past a squash, and no content match once
    the tree has moved on.
    """
    ms, child, branch = landed_tree(session, workspace, repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        assert publish_and_settle(session, ms, workspace).ok
    session.refresh(ms)
    ms.on_base_sha = git(repo, "rev-parse", "main").stdout.strip()
    session.add(ms)
    session.commit()
    return ms, child, branch


def test_a_settled_root_does_not_answer_for_the_children_its_landing_contains(
    session, workspace, repo
):
    """lg-carry-product-3337: the root's own answer is not its children's.

    `on_base_sha` records the publish that settled the root; `landed_sha` tracks
    the branch tip, which every later landing advances. So a child contained in
    the root's landing may have landed long after the publish that settled it,
    and reading the root's answer as the child's settled five landings that are
    provably not on the base. Only a recorded published tip can answer.
    """
    ms, child, _ = _publish_and_settle_the_root_only(session, workspace, repo)
    assert not child.on_base_sha
    ms.landed_sha = child.landed_sha
    session.add(ms)
    session.commit()

    record_base_holdings(session)

    session.refresh(child)
    assert not child.on_base_sha
    assert delivery_of(session, child).state is Delivery.LANDED_NOT_ON_BASE


def test_a_landing_the_publish_did_not_carry_is_still_not_on_the_base(session, workspace, repo):
    ms, _, branch = _publish_and_settle_the_root_only(session, workspace, repo)
    later = make_tree_ticket(session, workspace, "ms-c2", parent=ms)
    git(repo, "branch", later.branch, branch)
    commit_on(repo, later.branch, "c2.txt", "landed after the publish\n")
    assert land_ticket(session, later, workspace).ok
    session.refresh(later)

    record_base_holdings(session)

    session.refresh(later)
    assert not later.on_base_sha
    assert delivery_of(session, later).state is Delivery.LANDED_NOT_ON_BASE


def _merged_entry(session, workspace, branch: str, *, head: str, merge_commit: str, position: int):
    """The merge queue's record of one publish: the tip it cut and the commit it produced."""
    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        pr_number=position,
        source_branch=branch,
        head_sha=head,
        base_branch="main",
        position=position,
        state=MergeQueueState.MERGED,
        merge_commit=merge_commit,
    )
    session.add(entry)
    session.commit()
    return entry


def test_a_published_cut_settles_the_children_it_carried_and_no_others(session, workspace, repo):
    """lg-carry-product-3337: the publish's own record answers, where the root cannot.

    The cut is squashed onto the base, so neither ancestry nor — once the tree
    has moved on — a content match finds it. The merge queue kept the tip it
    admitted beside the base commit it produced, and that pair is the answer:
    the landing the tip contained is on the base at that commit, and the one
    that landed after the cut is not.
    """
    ms, child, branch = landed_tree(session, workspace, repo)
    cut = git(repo, "rev-parse", branch).stdout.strip()
    squash_onto_remote_main(repo)
    merge_commit = git(repo, "rev-parse", "main").stdout.strip()
    _merged_entry(session, workspace, branch, head=cut, merge_commit=merge_commit, position=1)
    later = make_tree_ticket(session, workspace, "ms-c2", parent=ms)
    git(repo, "branch", later.branch, branch)
    commit_on(repo, later.branch, "c2.txt", "landed after the cut\n")
    assert land_ticket(session, later, workspace).ok
    session.refresh(later)

    # The tree's own answer, without the per-ticket content match behind it: a
    # squash leaves no ancestry, so only the recorded cut can settle a child.
    held = _tree_holdings(session, repo, workspace, branch, [child, later], base_shas(repo, "main"))

    assert held.get(child.id) == merge_commit
    assert later.id not in held

    record_base_holdings(session)

    session.refresh(child)
    session.refresh(later)
    assert child.on_base_sha == merge_commit
    assert delivery_of(session, child).state is Delivery.ON_BASE
    assert not later.on_base_sha


def test_a_cut_whose_merge_commit_the_base_lacks_settles_nothing(session, workspace, repo):
    """A recorded merge commit is not taken on trust: the base is still asked for it."""
    _, child, branch = landed_tree(session, workspace, repo)
    cut = git(repo, "rev-parse", branch).stdout.strip()
    stranded = commit_on(repo, branch, "e.txt", "the publish never reached main\n")
    _merged_entry(session, workspace, branch, head=cut, merge_commit=stranded, position=1)

    held = _tree_holdings(session, repo, workspace, branch, [child], base_shas(repo, "main"))

    assert held == {}
