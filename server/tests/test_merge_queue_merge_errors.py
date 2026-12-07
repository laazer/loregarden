"""A merge call that errors is not a refusal until GitHub says the PR did not merge.

`gh pr merge` can merge and still fail (a 504 on it, or on the read that
confirms it), and the merge itself moves the base. Read as a refusal, that
error restaged a PR that had already landed: its pushes to the merged branch
were refused as stale until the entry failed (laazer/loregarden#1048).
"""

from __future__ import annotations

from loregarden.models.domain import MergeQueueState, MergeQueueWait
from loregarden.services.pull_request_merge import MergeFailed
from tests.test_merge_queue_loop import (  # noqa: F401 - pytest fixtures
    _cycle,
    _move_main,
    entry_fixture,
    git,
    github_fixture,
    origin_fixture,
    repo_fixture,
    session_fixture,
    workspace_fixture,
)

UNCONFIRMED = "merged, but could not confirm it: HTTP 504: 504 Gateway Timeout"


def _staged_and_green(session, workspace, github, entry) -> None:
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    github.pass_everything = True


def _merge_then(github, *, error: str, unreachable: bool = False):
    """GitHub merges, then the call reports `error` (and GitHub stops answering)."""
    real = github.merge

    def merge(number: int, head_sha: str) -> str:
        real(number, head_sha)
        github.unreachable = unreachable
        raise MergeFailed(error)

    github.merge = merge


def _refuse(github, *, error: str, first=None):
    """GitHub merges nothing and says `error`, after `first` runs (another landing)."""

    def merge(number: int, head_sha: str) -> str:
        github.merges.append((number, head_sha))
        if first is not None:
            first()
        raise MergeFailed(error)

    github.merge = merge


def test_a_merge_that_landed_but_errored_is_recorded_merged_not_restaged(
    session, workspace, origin, github, entry
):
    _staged_and_green(session, workspace, github, entry)
    staged_tree = entry.staged_tree
    _merge_then(github, error=UNCONFIRMED)

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED
    landed = git(origin, "rev-parse", "refs/heads/main")
    assert entry.merge_commit == landed
    assert entry.landed_tree == staged_tree
    assert len(github.merges) == 1


def test_a_merge_that_errored_while_github_stops_answering_waits_merging_then_settles(
    session, workspace, origin, github, entry
):
    _staged_and_green(session, workspace, github, entry)
    _merge_then(github, error=UNCONFIRMED, unreachable=True)

    report = _cycle(session, workspace, github)
    session.refresh(entry)

    assert any(f"PR #{entry.pr_number}" in error for error in report.errors)
    assert entry.state is MergeQueueState.MERGING
    assert entry.wait is MergeQueueWait.GITHUB_UNREACHABLE
    assert entry.staged_sha, "an unanswered merge keeps what it staged"

    github.unreachable = False
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED
    assert entry.merge_commit == git(origin, "rev-parse", "refs/heads/main")
    assert len(github.merges) == 1


def test_a_refusal_after_the_base_moved_restages(session, workspace, repo, github, entry):
    _staged_and_green(session, workspace, github, entry)
    _refuse(github, error="Base branch was modified", first=lambda: _move_main(repo, "other.txt"))

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.QUEUED
    assert entry.wait is MergeQueueWait.BASE_MOVED
    assert entry.staged_sha == ""


def test_a_refusal_on_a_still_base_fails_the_entry_with_githubs_words(
    session, workspace, github, entry
):
    _staged_and_green(session, workspace, github, entry)
    _refuse(github, error="Pull request is not mergeable")

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "Pull request is not mergeable" in entry.detail
