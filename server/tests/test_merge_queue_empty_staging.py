"""The queue stages nothing the base already holds (lg-monitor-escalations-3432).

The publish asks whether a tree adds anything to the base before it cuts
(lg-carry-product-3358), but the base it asks about is the one it fetched when
it started. A publish then waits on its land verification — 817's waited over
half an hour in line for host capacity on 2026-12-18 — and #1505, the same
tree's earlier PR, merged in between. The PR it opened (#1508) was admitted,
and the queue cut it onto the new base tip: a commit whose tree *was* that
tip's tree. It pushed it, ran CI over a diff of nothing, and held the head slot
until the invariant's repair withdrew it, twice (22:48Z and 23:15Z).

The queue's cut is the one step every entry passes, whoever enqueued it — a
publish, a PR admitted by number, a retry — so the check sits there.
"""

from __future__ import annotations

from loregarden.models.domain import MergeQueueState
from loregarden.services.empty_staging_invariant import entries_staging_their_base_tree
from tests.test_merge_queue_loop import (  # noqa: F401 - pytest fixtures
    ENTRY_BRANCH,
    ENTRY_FILE,
    _cycle,
    commit_file,
    entry_fixture,
    git,
    github_fixture,
    origin_fixture,
    repo_fixture,
    session_fixture,
    workspace_fixture,
)


def _base_takes_the_entrys_work(repo) -> str:
    """The entry's own change squash-merged onto the base, as #1505 did for 817."""
    sha = commit_file(repo, "main", ENTRY_FILE, f"{ENTRY_FILE} work\n")
    git(repo, "push", "-q", "origin", "main")
    return sha


def test_an_entry_whose_cut_is_the_base_tips_own_tree_is_withdrawn_unpushed(
    session, workspace, repo, origin, github, entry
):
    publish_ref = f"refs/heads/publish/{ENTRY_BRANCH}"
    head_before = git(origin, "rev-parse", publish_ref)
    base = _base_takes_the_entrys_work(repo)

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.WITHDRAWN, entry.detail
    assert "the diff is empty" in entry.detail
    assert base[:12] in entry.detail
    assert git(origin, "rev-parse", publish_ref) == head_before, "nothing was pushed"
    assert (entry.staged_sha, entry.staged_tree, entry.pushed_sha) == ("", "", "")
    assert entries_staging_their_base_tree(session) == []


def test_an_entry_that_still_adds_something_is_staged_as_before(
    session, workspace, repo, origin, github, entry
):
    commit_file(repo, "main", "other.txt", "unrelated\n")
    git(repo, "push", "-q", "origin", "main")

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TESTING, entry.detail
    assert entry.staged_tree
