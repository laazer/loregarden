"""A merge call that errors is not a refusal until GitHub says the PR did not merge.

`gh pr merge` can merge and still fail (a 504 on it, or on the read that
confirms it), and the merge itself moves the base. Read as a refusal, that
error restaged a PR that had already landed: its pushes to the merged branch
were refused as stale until the entry failed (laazer/loregarden#1048).

A server error on a PR that did not merge is not a refusal either: one ``502 Bad
Gateway`` stopped a PR with every check green (laazer/loregarden#1546). The merge
is asked for again on the same tested commit, within `merge_queue_auto_retries`.
"""

from __future__ import annotations

import subprocess
from datetime import timedelta
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import (
    Approval,
    LandingHold,
    LandingHoldAction,
    MergeQueueState,
    MergeQueueStopReason,
    MergeQueueWait,
    comparable_utc,
    utcnow,
)
from loregarden.services import pull_request_merge
from loregarden.services.merge_queue import transition
from loregarden.services.pull_request_merge import MergeFailed
from sqlmodel import select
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

BAD_GATEWAY = "HTTP 502: 502 Bad Gateway (https://api.github.com/graphql)"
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


def _gh_fails_first(github, *stderrs: str):
    """The real `squash_merge` hears each of `stderrs` from `gh`; then GitHub merges."""
    real = github.merge
    pending = list(stderrs)

    def merge(number: int, head_sha: str) -> str:
        if not pending:
            return real(number, head_sha)
        github.merges.append((number, head_sha))
        failed = subprocess.CompletedProcess([], 1, "", pending.pop(0))
        with mock.patch.object(pull_request_merge, "run_gh", return_value=failed):
            return pull_request_merge.squash_merge(github.origin, number, head_sha)

    github.merge = merge


def test_a_502_then_success_lands_the_tested_commit_without_new_ci(
    session, workspace, origin, github, entry
):
    _staged_and_green(session, workspace, github, entry)
    staged_sha, staged_tree, attempts = entry.staged_sha, entry.staged_tree, entry.attempts
    _gh_fails_first(github, BAD_GATEWAY)

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGING
    assert entry.wait is MergeQueueWait.GITHUB_UNREACHABLE
    assert (entry.auto_retries, entry.staged_sha) == (1, staged_sha)
    assert "502 Bad Gateway" in entry.detail
    assert not session.exec(select(Approval)).all(), "no card while retries remain"

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED, entry.detail
    assert entry.landed_tree == staged_tree
    assert entry.merge_commit == git(origin, "rev-parse", "refs/heads/main")
    # The same commit both times, and no second staging: nothing for CI to run on.
    assert github.merges == [(entry.pr_number, staged_sha)] * 2
    assert entry.attempts == attempts
    assert git(origin, "rev-parse", f"refs/heads/{entry.pr_head_branch}") == staged_sha


def test_a_5xx_past_the_bound_stops_saying_github_errored(session, workspace, github, entry):
    _staged_and_green(session, workspace, github, entry)
    bound = settings.merge_queue_auto_retries
    assert bound > 0
    _gh_fails_first(github, *[BAD_GATEWAY] * (bound + 1))

    for spent in range(1, bound + 1):
        _cycle(session, workspace, github)
        session.refresh(entry)
        assert (entry.state, entry.auto_retries) == (MergeQueueState.MERGING, spent)
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert entry.stop_reason is MergeQueueStopReason.MERGE_UNANSWERED
    assert "GitHub errored" in entry.detail and "502 Bad Gateway" in entry.detail
    assert len(github.merges) == bound + 1
    assert session.exec(select(Approval)).all() == [], "asked again later, not of a person"
    assert session.get(LandingHold, entry.ticket_id).action is LandingHoldAction.RETRY


@pytest.mark.parametrize(
    "refusal",
    [
        "HTTP 405: Pull Request is not mergeable (https://api.github.com/repos/o/r/pulls/7/merge)",
        "GraphQL: Required status check is expected. (mergePullRequest)",
        "X Pull request o/r#502 is not mergeable: the base branch policy prohibits the merge.",
    ],
)
def test_a_real_refusal_is_not_retried(session, workspace, github, entry, refusal):
    _staged_and_green(session, workspace, github, entry)
    _gh_fails_first(github, refusal)

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert (entry.stop_reason, entry.auto_retries) == (MergeQueueStopReason.MERGE_REFUSED, 0)
    assert refusal in entry.detail
    assert len(github.merges) == 1


def test_a_502_whose_merge_lands_late_settles_without_asking_again(
    session, workspace, origin, github, entry
):
    _staged_and_green(session, workspace, github, entry)
    land = github.merge
    _gh_fails_first(github, BAD_GATEWAY)
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.MERGING
    land(entry.pr_number, entry.staged_sha)
    asked = len(github.merges)

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED
    assert entry.merge_commit == git(origin, "rev-parse", "refs/heads/main")
    assert len(github.merges) == asked


def test_a_502_after_the_base_moved_restages(session, workspace, repo, github, entry):
    _staged_and_green(session, workspace, github, entry)
    _gh_fails_first(github, BAD_GATEWAY)
    failing = github.merge

    def move_then_fail(number: int, head_sha: str) -> str:
        _move_main(repo, "other.txt")
        return failing(number, head_sha)

    github.merge = move_then_fail
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert (entry.state, entry.wait) == (MergeQueueState.QUEUED, MergeQueueWait.BASE_MOVED)
    assert (entry.staged_sha, entry.auto_retries) == ("", 0)


def test_a_retried_merge_is_not_timed_out_by_the_time_its_checks_took(
    session, workspace, github, entry
):
    """Checks that passed just inside the limit leave no room for a retry without a new wait."""
    _staged_and_green(session, workspace, github, entry)
    limit = timedelta(seconds=settings.merge_queue_check_timeout_seconds)
    transition(
        session,
        entry,
        MergeQueueState.TESTING,
        testing_started_at=utcnow() - limit + timedelta(minutes=1),
    )
    _gh_fails_first(github, BAD_GATEWAY)

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGING
    assert utcnow() - comparable_utc(entry.testing_started_at) < timedelta(minutes=1)
