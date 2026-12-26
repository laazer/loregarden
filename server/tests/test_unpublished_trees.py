"""Landed work the base lacks always has a publish, a published tip, or a card behind it.

`integration/lg-run-durability-314` held 679's tests unpublished from
2026-10-12 until an audit found it on 2026-11-03: no publish running, none of
its tip, no card. `landed_work_reaches_the_base` detects that and publishes.
"""

from __future__ import annotations

import os
import subprocess
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest
from loregarden.models.domain import (
    InvariantReentry,
    LandingHold,
    MergeQueueAdmission,
)
from loregarden.services import merge_queue, publish_cards, tree_publish_scheduler
from loregarden.services import unpublished_trees as unpublished_trees_module
from loregarden.services.git import git_automation
from loregarden.services.integration_branch_moves import move_integration_branch
from loregarden.services.invariant_registry import (
    HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED,
    INVARIANTS,
    LANDED_WORK_REACHES_THE_BASE,
)
from loregarden.services.landing import land_before_done
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.tree_publish_owner import landing_owns_its_publish
from loregarden.services.unpublished_trees import (
    hand_written_violations,
    publish_trees,
    unpublished_trees,
    violations,
)
from sqlmodel import Session
from tests.tree_publish_helpers import (
    NO_PUSH_CHAIN,
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    repo_with_remote,
    squash_onto_remote_main,
    tree_with_child_branch,
)
from tests.tree_publish_helpers import (
    pending_publish_cards as _cards,
)
from tests.tree_publish_helpers import (
    refuse_publish_pushes as _refuse_publish_pushes,
)
from tests.worktree_helpers import commit_on, git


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
    return make_workspace(session, repo, "unpublished-trees")


def _conflict_with_base(repo) -> None:
    commit_on(repo, "main", "c1.txt", "the base's own c1\n")
    git(repo, "push", "-q", "origin", "main")


def _base_moves_before_publish(repo):
    """The base takes a conflicting commit after the landing, before its publish.

    A landing refreshes its target from the base first, so a conflict already on
    the base is met by the landing itself; the publish cut conflicts only when the
    base moved in between.
    """
    publish = tree_publish_scheduler.run_tree_publish

    def run(root_id: str, workspace_id: str) -> None:
        _conflict_with_base(repo)
        publish(root_id, workspace_id)

    return (tree_publish_scheduler, "run_tree_publish", {"side_effect": run})


def _crash(*_args, **_kwargs):
    raise RuntimeError("publish blew up")


_QUEUE_REFUSES = merge_queue.Admission(MergeQueueAdmission.NO_PULL_REQUEST, "no pull request")

#: ending -> (arrange the repo, the fake `gh`, repo -> (object, attribute, patch kwargs) or None)
ENDINGS = {
    "published": (lambda tmp_path, repo: None, fake_gh(), lambda repo: None),
    "auto_merge refused": (
        lambda tmp_path, repo: None,
        fake_gh(),
        lambda repo: (merge_queue, "enqueue", {"return_value": _QUEUE_REFUSES}),
    ),
    "open_pr refused": (lambda tmp_path, repo: None, fake_gh(failing="create"), lambda repo: None),
    "push refused": (
        lambda tmp_path, repo: _refuse_publish_pushes(repo),
        fake_gh(),
        lambda repo: None,
    ),
    "cut conflicts": (lambda tmp_path, repo: None, fake_gh(), _base_moves_before_publish),
    "publish crashed": (
        lambda tmp_path, repo: None,
        fake_gh(),
        lambda repo: (tree_publish_scheduler, "publish_tree", {"side_effect": _crash}),
    ),
}


#: The endings a retry or a repair turn is owed for (`landing_holds`), so no card yet.
MACHINES_MOVE = {"cut conflicts", "publish crashed"}


@pytest.mark.parametrize("ending", list(ENDINGS))
def test_every_way_a_landing_ends_leaves_its_tree_delivered_held_or_carded(
    session, workspace, repo, tmp_path, ending
):
    """The guard: each way a landing's publish can end, through `land_before_done`.

    A landing schedules its tree's publish; the publish pushes the tip or files a
    card. None of the endings may leave the tree in the invariant's state.
    """
    arrange, gh, patch_for = ENDINGS[ending]
    ms, child, _ = tree_with_child_branch(session, workspace, repo)
    arrange(tmp_path, repo)
    patch = patch_for(repo)

    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(git_automation, "_gh", side_effect=gh))
        if patch is not None:
            target, attribute, kwargs = patch
            stack.enter_context(mock.patch.object(target, attribute, **kwargs))
        assert land_before_done(session, child, mock.Mock(), [], stage_key="done")

    session.expire_all()
    assert unpublished_trees(session) == []
    held = session.get(LandingHold, ms.id) is not None
    assert held is (ending in MACHINES_MOVE), f"{ending}: held={held}"
    a_persons = ending != "published" and not held
    assert len(_cards(session, ms)) == int(a_persons), f"{ending} left the wrong cards"


def test_a_failed_repair_leaves_a_card_and_stops_reporting(session, workspace, repo, tmp_path):
    ms, _, _ = landed_tree(session, workspace, repo)
    _refuse_publish_pushes(repo)

    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        assert publish_trees(session, violations(session)) == 1

    assert len(_cards(session, ms)) == 1
    assert violations(session) == [], "the card is in front of a person now"


def test_a_card_holds_off_only_the_tip_it_was_filed_for(session, workspace, repo):
    """lg-code-knowledge-273, 2026-12-10: the publish card named a conflict a merge
    turn then resolved, and the card held off every publish of the resolved tip."""
    ms, _, branch = landed_tree(session, workspace, repo)
    _refuse_publish_pushes(repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        publish_trees(session, violations(session))
    assert len(_cards(session, ms)) == 1
    assert violations(session) == []

    commit_on(repo, branch, "resolved.txt", "the merge turn's resolution\n")

    [found] = hand_written_violations(session)
    assert found.subject_id == ms.id
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        assert publish_trees(session, [found]) == 1
    assert len(_cards(session, ms)) == 1, "the failure refreshes the card a person has"
    assert hand_written_violations(session) == [], "the card now answers for the new tip"


def test_after_a_restart_a_card_older_than_the_tip_does_not_hold_it_off(session, workspace, repo):
    """The tip a card was filed for is known only in the process that filed it."""
    ms, _, _ = landed_tree(session, workspace, repo)
    _refuse_publish_pushes(repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        publish_trees(session, violations(session))
    publish_cards._CARD_TIPS.clear()
    assert violations(session) == [], "the tip was committed before the card"

    [card] = _cards(session, ms)
    card.created_at = card.created_at - timedelta(hours=1)
    session.add(card)
    session.commit()

    assert [v.subject_id for v in violations(session)] == [ms.id]


def test_a_tip_the_base_holds_by_squash_is_not_a_violation(session, workspace, repo):
    landed_tree(session, workspace, repo)
    squash_onto_remote_main(repo)

    assert violations(session) == []


def test_a_chain_that_never_pushes_is_not_read(session, workspace, repo):
    landed_tree(session, workspace, repo, chain=NO_PUSH_CHAIN)

    assert violations(session) == []


def test_a_branch_no_root_is_keyed_by_is_not_read(session, workspace, repo):
    landed_tree(session, workspace, repo)
    git(repo, "branch", "integration/ms-signed-rebuild", "integration/ms")
    commit_on(repo, "integration/ms-signed-rebuild", "rebuilt.txt", "x\n")

    assert [v.detail.split(" ")[0] for v in violations(session)] == ["integration/ms"]


def test_the_same_tip_is_not_published_again_within_the_hour(session, workspace, repo):
    """A publish that returns without recording itself must not become a push per tick."""
    landed_tree(session, workspace, repo)
    found = violations(session)

    with mock.patch.object(tree_publish_scheduler, "publish_tree") as publish:
        publish.return_value = tree_publish_scheduler.PublishOutcome(
            ok=True, branch="", skipped=True
        )
        assert publish_trees(session, found) == 1
        assert publish_trees(session, found) == 0
    assert publish.call_count == 1


def test_it_is_registered_as_a_defect_and_scheduled():
    assert LANDED_WORK_REACHES_THE_BASE in INVARIANTS
    assert LANDED_WORK_REACHES_THE_BASE.reentry is InvariantReentry.DEFECT
    assert LANDED_WORK_REACHES_THE_BASE.name in [step.name for step in PERIODIC_STEPS]


# --- a tip from outside loregarden is expected, and still published ----------------------
# About 25 of the December re-entry passes were people's own sessions committing or
# `update-ref`-ing an integration branch: no loregarden writer moved the tip, so no
# guard of ours could have started its publish.


def test_a_tip_a_loregarden_writer_moved_to_is_the_defect_invariants(session, workspace, repo):
    ms, _, _ = landed_tree(session, workspace, repo)

    assert [v.subject_id for v in violations(session)] == [ms.id]
    assert hand_written_violations(session) == []


def test_a_tip_written_by_hand_is_the_expected_invariants_and_its_repair_publishes_it(
    session, workspace, repo
):
    ms, _, branch = landed_tree(session, workspace, repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        publish_trees(session, violations(session))
    commit_on(repo, branch, "by-hand.txt", "a person's own commit on the branch\n")

    assert violations(session) == []
    [found] = hand_written_violations(session)
    assert found.subject_id == ms.id
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        assert HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED.repair(session, [found]) == 1
    session.refresh(ms)
    assert ms.landed_sha == git(repo, "rev-parse", branch).stdout.strip()
    assert hand_written_violations(session) == []


def test_a_hand_written_tip_loregarden_then_moves_past_is_the_defect_invariants_again(
    session, workspace, repo, scheduled
):
    """Only the tip decides: a move by one of our writers puts a ledger row at it.

    The move's own publish (`publish_after_move`) is stubbed, so the tip stays
    unpublished and the question is only whose invariant reads it."""
    ms, _, branch = landed_tree(session, workspace, repo)
    by_hand = commit_on(repo, branch, "by-hand.txt", "x\n")
    _move_to(session, workspace, repo, branch, _commit_onto(repo, by_hand, "ours.txt"))

    assert [v.subject_id for v in violations(session)] == [ms.id]
    assert hand_written_violations(session) == []


def test_the_hand_written_invariant_is_registered_expected_with_a_repair_and_scheduled():
    invariant = HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED
    assert invariant in INVARIANTS
    assert invariant.reentry is InvariantReentry.EXPECTED
    assert invariant.repair is not None
    assert invariant.name in [step.name for step in PERIODIC_STEPS]


# --- a move that only brings the base in adds nothing to publish ------------------------
# About 52 of the 90 December passes: `target_branch.refresh` and the merge turn moved
# a published tree's tip by taking the base in, and the open publish still carried
# every landing. A merge that resolved a conflict wrote content of its own.


def _merge_base_into(repo, branch: str, *, extra: str = "") -> str:
    """Merge the base into ``branch`` by plumbing; ``extra`` adds a file of its own
    to the merge's tree, as a conflict resolution does. Returns the merge."""
    tree = git(repo, "merge-tree", "--write-tree", branch, "main").stdout.splitlines()[0]
    if extra:
        scratch = git(repo, "commit-tree", tree, "-p", branch, "-m", "scratch").stdout.strip()
        git(repo, "branch", "-f", "resolution", scratch)
        commit_on(repo, "resolution", extra, "resolved by hand\n")
        tree = git(repo, "rev-parse", "resolution^{tree}").stdout.strip()
    merge = git(
        repo, "commit-tree", tree, "-p", branch, "-p", "main", "-m", "Refresh from main"
    ).stdout.strip()
    git(repo, "update-ref", "-m", "refresh", f"refs/heads/{branch}", merge)
    return merge


@pytest.fixture(name="published_tree")
def published_tree_fixture(session, workspace, repo):
    """A landed tree whose tip is published, then a base commit nobody conflicts with."""
    ms, _, branch = landed_tree(session, workspace, repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        publish_trees(session, violations(session))
    session.refresh(ms)
    assert ms.landed_sha == git(repo, "rev-parse", branch).stdout.strip(), "setup: published"
    commit_on(repo, "main", "base-only.txt", "the base moved\n")
    git(repo, "push", "-q", "origin", "main")
    return ms, branch


def test_a_clean_refresh_from_the_base_leaves_the_tree_published(session, repo, published_tree):
    _, branch = published_tree
    _merge_base_into(repo, branch)

    assert violations(session) == []


def test_a_merge_that_resolved_something_is_landed_work_to_publish(session, repo, published_tree):
    ms, branch = published_tree
    _merge_base_into(repo, branch, extra="resolution.txt")

    assert [v.subject_id for v in hand_written_violations(session)] == [ms.id]


def test_a_commit_of_its_own_after_a_refresh_is_landed_work_to_publish(
    session, repo, published_tree
):
    ms, branch = published_tree
    _merge_base_into(repo, branch)
    commit_on(repo, branch, "more.txt", "new landed work\n")

    assert [v.subject_id for v in hand_written_violations(session)] == [ms.id]


def test_the_entry_time_is_when_the_branch_moved_not_when_its_tip_was_written(
    session, workspace, repo
):
    """817 on 2026-12-19: an `update-ref` to a commit written earlier read as that
    commit's time, so a move after the guard could read as backlog."""
    landed_tree(session, workspace, repo)
    branch = "integration/ms"
    old = git(repo, "rev-parse", branch).stdout.strip()
    written = "2026-01-01T00:00:00+00:00"
    tree = git(repo, "rev-parse", f"{old}^{{tree}}").stdout.strip()
    aged = subprocess.run(
        ["git", "commit-tree", tree, "-p", old, "-m", "written long ago"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_COMMITTER_DATE": written, "GIT_AUTHOR_DATE": written},
    ).stdout.strip()
    before = datetime.now(timezone.utc) - timedelta(seconds=5)
    git(repo, "update-ref", "-m", "by hand", f"refs/heads/{branch}", aged)

    [found] = hand_written_violations(session)
    assert found.entered_at is not None and found.entered_at >= before


# --- a move starts the publish it leaves owed (`publish_after_move`) ---------------------
# Only the landing started one, so refresh, the uncarded merge turn and repair each
# left the tree for this invariant's repair to find a pass later.


def _move_to(session, workspace, repo, branch: str, new_tip: str) -> None:
    move_integration_branch(session, workspace, branch, new_tip, "test move", writer="tests.move")


def _commit_onto(repo, parent: str, filename: str) -> str:
    """A commit on ``parent`` adding ``filename``, written without moving any ref."""
    git(repo, "branch", "-f", "scratch-move", parent)
    return commit_on(repo, "scratch-move", filename, f"{filename}\n")


@pytest.fixture(name="scheduled")
def scheduled_fixture():
    with mock.patch.object(unpublished_trees_module, "schedule_tree_publish") as schedule:
        yield schedule


def test_a_move_that_adds_landed_work_starts_its_trees_publish(
    session, workspace, repo, published_tree, scheduled
):
    ms, branch = published_tree
    _move_to(session, workspace, repo, branch, _commit_onto(repo, branch, "moved-in.txt"))

    scheduled.assert_called_once_with(ms.id, workspace.id)


def test_a_move_that_only_brings_the_base_in_starts_nothing(
    session, workspace, repo, published_tree, scheduled
):
    _, branch = published_tree
    tree = git(repo, "merge-tree", "--write-tree", branch, "main").stdout.splitlines()[0]
    merge = git(repo, "commit-tree", tree, "-p", branch, "-p", "main", "-m", "refresh").stdout
    _move_to(session, workspace, repo, branch, merge.strip())

    scheduled.assert_not_called()


def test_a_move_while_the_tree_publishes_starts_nothing(
    session, workspace, repo, published_tree, scheduled
):
    """The publish moves the branch itself; its own moves must not queue another."""
    ms, branch = published_tree
    with mock.patch.object(unpublished_trees_module, "publish_in_flight", return_value=True):
        _move_to(session, workspace, repo, branch, _commit_onto(repo, branch, "mid-publish.txt"))

    scheduled.assert_not_called()


def test_a_move_whose_tree_cannot_be_read_stays_moved_and_says_so(
    session, workspace, repo, published_tree, scheduled, caplog
):
    _, branch = published_tree
    new_tip = _commit_onto(repo, branch, "unreadable.txt")
    with mock.patch.object(
        unpublished_trees_module, "integration_tips", side_effect=RuntimeError("git is gone")
    ):
        _move_to(session, workspace, repo, branch, new_tip)

    assert git(repo, "rev-parse", branch).stdout.strip() == new_tip
    assert "could not be read: git is gone" in caplog.text
    scheduled.assert_not_called()


def test_a_landings_own_moves_are_left_to_the_landing(
    session, workspace, repo, published_tree, scheduled
):
    """`land_ticket` refreshes and lands, then the landing publishes (`tree_delivery.landed`)."""
    _, branch = published_tree
    with landing_owns_its_publish():
        _move_to(session, workspace, repo, branch, _commit_onto(repo, branch, "landing.txt"))

    scheduled.assert_not_called()
