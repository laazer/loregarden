"""A landing whose publish ref moved under it ends without moving anything.

The loser of 2026-12-15's pair would have moved
`publish/integration/lg-carry-product-817` to `94e3878ddf0f`, a tree with
neither of the test fixes that were blocking the landing, resetting PR #1393's
head and guaranteeing a sixth identical CI failure. Nothing in its path re-read
whether the publish ref had moved on since it cut (lg-milestone-that-3350).

So the publish ref is read again after verification, and compared against the
two values this landing may legitimately find there: the sha it leased before it
cut, and the sha it cut. Anything else is a landing that can no longer ship, and
it ends `ok=True, skipped=True` — not a failure, because a failure files a card
sending a person to republish a tree that is already correctly published.

The discriminator is the value this landing RECORDED, never "my cut is not the
publish tip": a healthy landing in flight has, by construction, a cut that is
neither the publish tip nor the PR head, since nothing is pushed until the
verification passes. The healthy cases below are the ones that matter.
"""

from __future__ import annotations

from unittest import mock

import pytest
from loregarden.services import publish_tree as publish_tree_module
from loregarden.services.git import git_automation
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.publish_tree import publish_tree
from loregarden.services.tree_publish_scheduler import publish_and_settle
from sqlmodel import Session
from tests.tree_publish_helpers import (
    clear_process_state,
    landed_tree,
    make_workspace,
    pending_publish_cards,
    refuse_publish_pushes,
    repo_with_remote,
)
from tests.worktree_helpers import git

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
    return make_workspace(session, repo, "superseded-landing")


def _sha(repo, ref="HEAD") -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def _remote_sha(repo, branch) -> str:
    out = git(repo, "ls-remote", "origin", f"refs/heads/{branch}").stdout.split()
    return out[0] if out else ""


def _another_commit(repo) -> str:
    """A commit nobody in this tree cut: what a second landing's publish would hold."""
    head = _sha(repo, "main")
    made = git(repo, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "another landing's cut")
    return made.stdout.strip()


def _set_publish_ref(repo, branch: str, sha: str) -> None:
    git(repo, "push", "-q", "-f", "origin", f"{sha}:refs/heads/{publish_ref_for(branch)}")


def _during_verification(action):
    """Run ``action`` between the cut and the end of its verification.

    The window the defect lives in: the cut is made, the ~30 minute suite runs,
    and the second landing pushes while it does.
    """
    verify = publish_tree_module._verify_cut  # noqa: SLF001

    def verify_then(*args, **kwargs):
        verdict = verify(*args, **kwargs)
        action()
        return verdict

    return mock.patch.object(publish_tree_module, "_verify_cut", verify_then)


def _watch_the_cut():
    """Wraps `squash_onto` so a test can name the sha this landing cut."""
    cut: list[str] = []
    real = publish_tree_module.squash_onto

    def record(*args, **kwargs):
        outcome = real(*args, **kwargs)
        cut.append(outcome.sha)
        return outcome

    return mock.patch.object(publish_tree_module, "squash_onto", record), cut


# --- AC3: the re-read after verification ---------------------------------------------------


def test_a_publish_ref_that_moved_past_the_leased_sha_ends_the_landing(session, workspace, repo):
    """AC3. Neither the leased sha nor the cut: push nothing, move nothing, card nothing."""
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    interloper = _another_commit(repo)
    watch, cut = _watch_the_cut()

    with (
        watch,
        _during_verification(lambda: _set_publish_ref(repo, target, interloper)),
        mock.patch.object(
            git_automation, "push_commit_as", wraps=git_automation.push_commit_as
        ) as push,
    ):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and outcome.skipped, outcome.detail
    assert leased[:12] in outcome.detail, outcome.detail
    assert cut[0][:12] in outcome.detail, outcome.detail
    push.assert_not_called()
    assert _remote_sha(repo, publish_ref_for(target)) == interloper, "the winner was overwritten"
    assert pending_publish_cards(session, ms) == [], (
        'a superseded landing must file no "Publish again" card'
    )


def test_a_publish_ref_still_holding_the_leased_sha_publishes(session, workspace, repo):
    """AC3's healthy case. Nothing moved, so this landing is the only one: it publishes.

    A check that ends every landing whose cut is not the publish tip passes the
    test above and stops the tree publishing at all. This is that mutation.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    watch, cut = _watch_the_cut()

    with watch:
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and not outcome.skipped, outcome.detail
    assert _remote_sha(repo, publish_ref_for(target)) == cut[0]


def test_an_unpublished_tree_whose_ref_is_still_absent_publishes(session, workspace, repo):
    """AC3's boundary: the first publish of a tree leased on absence, and absence held.

    "" is the leased value and the ref holds nothing. A comparison that treats
    absence as "the ref moved" refuses every first publish.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    assert _remote_sha(repo, publish_ref_for(target)) == ""

    outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and not outcome.skipped, outcome.detail
    assert _remote_sha(repo, publish_ref_for(target)) != ""


def test_a_publish_ref_already_holding_this_landings_own_cut_is_not_superseded(
    session, workspace, repo
):
    """AC3. Finding your own cut there means your push already won, not that you lost.

    A check written as "the ref is not what I leased" — without the second arm —
    turns a won race into a skipped publish, and the tree's landings are never
    recorded against the tip that is in fact published.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    watch, cut = _watch_the_cut()

    def publish_the_cut_from_under_us():
        _set_publish_ref(repo, target, cut[0])

    with watch, _during_verification(publish_the_cut_from_under_us):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok, outcome.detail
    assert not outcome.skipped, "its own cut on the ref is a won race, not a superseded landing"
    assert _remote_sha(repo, publish_ref_for(target)) == cut[0]
    session.refresh(ms)
    assert ms.landed_sha, "a won race must still record the tree's landings"


# --- AC10: a push the lease refuses is a skip, not a card ----------------------------------


def test_a_push_the_lease_refuses_comes_back_skipped_and_files_no_card(session, workspace, repo):
    """AC10. The ref moved between the re-read and the push: git refuses, nobody is paged.

    `report_publish_failure` would file "`<branch>` was not pushed... Publish
    again", sending a person to republish a tree that is already correctly
    published by the landing that won.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    _set_publish_ref(repo, target, _sha(repo, "main"))
    interloper = _another_commit(repo)
    real = publish_tree_module.publish_branch

    def move_the_ref_then_push(*args, **kwargs):
        _set_publish_ref(repo, target, interloper)
        return real(*args, **kwargs)

    with mock.patch.object(publish_tree_module, "publish_branch", move_the_ref_then_push):
        outcome = publish_and_settle(session, ms, workspace)

    assert outcome.ok, outcome.detail
    assert outcome.skipped, "a lease the publish ref outran is not a publish failure"
    assert _remote_sha(repo, publish_ref_for(target)) == interloper
    assert pending_publish_cards(session, ms) == [], outcome.detail


def test_a_push_that_fails_for_any_other_reason_still_files_its_card(session, workspace, repo):
    """AC10's boundary: only the lease refusal is a skip.

    A publish that answers `skipped=True` to every failed push is a silent
    failure: the tree stays unpublished and nothing is in front of anyone. The
    remote here refuses the ref outright, as a pull-only account does.
    """
    ms, _, _ = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    refuse_publish_pushes(repo)

    outcome = publish_and_settle(session, ms, workspace)

    assert not outcome.ok, outcome.detail
    assert outcome.failed_step == "push"
    assert len(pending_publish_cards(session, ms)) == 1
