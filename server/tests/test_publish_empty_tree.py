"""A publish whose tree is already the base tip's tree cuts nothing (lg-carry-product-3358).

#1406 and #1437 each cut a commit onto `publish/integration/<root>`, opened a
PR whose diff was empty and held the merge queue's head slot through a full CI
run, because ancestry could not see that the base already held every change.
Tree object ids can: the candidate is the merge of the two tips, and when that
merge is the base tip's own tree there is nothing to land.
"""

from __future__ import annotations

from unittest import mock

import pytest
from loregarden.models.domain import MergeQueueEntry, MergeQueueState, Ticket, Workspace
from loregarden.services import publish_tree as publish_tree_module
from loregarden.services.empty_staging_invariant import (
    entries_staging_their_base_tree,
    withdraw_empty_stagings,
)
from loregarden.services.git import git_automation
from loregarden.services.git.git_merge_noco import adds_nothing_to, rev, tree_of
from loregarden.services.publish_tree import publish_tree
from sqlmodel import Session, select
from tests.tree_publish_helpers import (
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    repo_with_remote,
    squash_onto_remote_main,
)
from tests.worktree_helpers import git


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "publish-empty")


@pytest.fixture(autouse=True)
def _clear():
    clear_process_state()
    yield
    clear_process_state()


def _remote_refs(repo) -> list[str]:
    out = git(repo, "ls-remote", "origin").stdout.splitlines()
    return [line.split("\t")[1] for line in out if "\t" in line]


def _entries(session) -> list[MergeQueueEntry]:
    return list(session.exec(select(MergeQueueEntry)).all())


def test_a_tree_whose_merge_equals_the_base_tip_cuts_nothing(session, workspace, repo):
    """The guard: nothing cut, nothing pushed, nothing enqueued, and the outcome says why.

    `work_is_on` is held at False for the one thing it is in the real defect:
    blind. Its answer is why the publish gets this far at all — #1437's base held
    the whole tree and ancestry still said "not there".
    """
    ms, child, target = landed_tree(session, workspace, repo)
    squash_onto_remote_main(repo)
    git(repo, "fetch", "-q", "origin", "main")
    before = _remote_refs(repo)

    with (
        mock.patch.object(publish_tree_module, "work_is_on", return_value=False),
        mock.patch.object(git_automation, "_gh", side_effect=fake_gh()) as gh,
    ):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and outcome.skipped
    assert outcome.pr_url == ""
    assert "adds nothing to main" in outcome.detail
    gh.assert_not_called()
    assert _remote_refs(repo) == before, "no publish ref was pushed"
    assert _entries(session) == [], "nothing was enqueued"
    session.refresh(child)
    assert child.on_base_sha == rev(repo, "refs/remotes/origin/main"), (
        "the child's work is recorded on the base tip it is already on"
    )


def test_a_base_that_takes_the_tree_during_verification_is_not_published_to(
    session, workspace, repo
):
    """lg-monitor-escalations-3432: the base moved while the cut waited to be verified.

    817's publish fetched main, found the tree non-empty against it, and then
    waited over half an hour in line for host capacity to verify its cut. #1505
    — the same tree's earlier PR — merged in between, and the publish pushed and
    enqueued #1508 anyway: a PR whose diff against the base it targets was
    empty. The question is asked again of the base as it stands at the push.
    """
    ms, child, _ = landed_tree(session, workspace, repo)
    verify = publish_tree_module._verify_cut

    def verify_while_the_base_takes_it(*args, **kwargs):
        squash_onto_remote_main(repo)
        return verify(*args, **kwargs)

    with (
        mock.patch.object(publish_tree_module, "_verify_cut", verify_while_the_base_takes_it),
        mock.patch.object(git_automation, "_gh", side_effect=fake_gh()) as gh,
    ):
        before = _remote_refs(repo)
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and outcome.skipped, outcome.detail
    assert outcome.pr_url == ""
    assert "adds nothing to main" in outcome.detail
    gh.assert_not_called()
    assert _remote_refs(repo) == before, "no publish ref was pushed"
    assert _entries(session) == [], "nothing was enqueued"
    session.refresh(child)
    assert child.on_base_sha == rev(repo, "refs/remotes/origin/main")


def test_a_tree_that_really_differs_still_publishes(session, workspace, repo):
    """AC 3: the guard answers only about an empty tree; a real change goes as before."""
    ms, _, target = landed_tree(session, workspace, repo)

    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and not outcome.skipped
    assert outcome.pr_url
    assert [entry.source_branch for entry in _entries(session)] == [target]


def test_the_equality_is_read_on_tree_ids_while_the_commit_ids_differ(session, workspace, repo):
    """AC 2: same content, different commits — a path diff would say the same, less exactly."""
    landed_tree(session, workspace, repo)
    squash_onto_remote_main(repo)
    git(repo, "fetch", "-q", "origin", "main")
    base_sha = rev(repo, "refs/remotes/origin/main")
    tip = rev(repo, "refs/heads/integration/ms")

    verdict = adds_nothing_to(repo, base_sha, tip)

    assert base_sha != tip, "the commits differ; only their trees are equal"
    assert verdict.decided and verdict.empty
    assert verdict.tree == verdict.base_tree == tree_of(repo, base_sha)


def test_a_tip_that_adds_a_file_is_not_empty(session, workspace, repo):
    landed_tree(session, workspace, repo)
    git(repo, "fetch", "-q", "origin", "main")

    verdict = adds_nothing_to(
        repo, rev(repo, "refs/remotes/origin/main"), rev(repo, "refs/heads/integration/ms")
    )

    assert verdict.decided and not verdict.empty
    assert verdict.tree != verdict.base_tree


def test_a_merge_git_cannot_compute_is_undecided_rather_than_empty(repo):
    verdict = adds_nothing_to(repo, "0" * 40, "1" * 40)

    assert not verdict.decided and not verdict.empty
    assert verdict.detail, "it says why it could not tell"


# --- re-entry: the invariant over live entries --------------------------------------


def _staged_entry(session, workspace, repo, *, staged_tree: str, base_sha: str) -> MergeQueueEntry:
    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        pr_number=1406,
        head_sha="a" * 40,
        position=1,
        state=MergeQueueState.TESTING,
        staged_sha="b" * 40,
        staged_tree=staged_tree,
        staged_base_sha=base_sha,
    )
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def test_an_entry_staging_the_base_tips_own_tree_is_a_violation(session, workspace, repo):
    base_sha = rev(repo, "refs/heads/main")
    entry = _staged_entry(
        session, workspace, repo, staged_tree=tree_of(repo, base_sha), base_sha=base_sha
    )

    [violation] = entries_staging_their_base_tree(session)

    assert violation.subject_id == entry.id
    assert "the diff is empty" in violation.detail


def test_the_repair_withdraws_it(session, workspace, repo):
    base_sha = rev(repo, "refs/heads/main")
    entry = _staged_entry(
        session, workspace, repo, staged_tree=tree_of(repo, base_sha), base_sha=base_sha
    )

    assert withdraw_empty_stagings(session, entries_staging_their_base_tree(session)) == 1

    session.refresh(entry)
    assert entry.state is MergeQueueState.WITHDRAWN
    assert entries_staging_their_base_tree(session) == []


def test_an_entry_staging_a_different_tree_is_not_a_violation(session, workspace, repo):
    base_sha = rev(repo, "refs/heads/main")
    _staged_entry(session, workspace, repo, staged_tree="c" * 40, base_sha=base_sha)

    assert entries_staging_their_base_tree(session) == []


def test_a_merged_entry_is_not_read(session, workspace, repo):
    base_sha = rev(repo, "refs/heads/main")
    entry = _staged_entry(
        session, workspace, repo, staged_tree=tree_of(repo, base_sha), base_sha=base_sha
    )
    entry.state = MergeQueueState.MERGED
    session.add(entry)
    session.commit()

    assert entries_staging_their_base_tree(session) == []


def test_a_base_commit_this_checkout_lacks_is_not_a_violation(session, workspace, repo):
    """Unreadable is not equal: the next pass asks again rather than withdrawing."""
    _staged_entry(session, workspace, repo, staged_tree="d" * 40, base_sha="e" * 40)

    assert entries_staging_their_base_tree(session) == []


def test_tickets_and_workspaces_are_untouched_by_detection(session, workspace, repo):
    """The detector is read-only: it must not write while the reconcile pass reads."""
    base_sha = rev(repo, "refs/heads/main")
    _staged_entry(session, workspace, repo, staged_tree=tree_of(repo, base_sha), base_sha=base_sha)

    entries_staging_their_base_tree(session)

    assert session.exec(select(Ticket)).all() == []
    assert len(session.exec(select(Workspace)).all()) == 1
