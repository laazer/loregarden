"""Pull requests the merge queue admits by number, with no ticket: an interactive session's.

Same harness as `test_merge_queue_loop`: real git (a bare ``origin`` and a
clone), GitHub faked at the `QueueGitHub` seam. GitHub's ``refs/pull/N/head``
is a symbolic ref in the bare origin pointing at the PR's head branch, so
`fetch_pull_head` fetches it for real and follows every push to the branch,
as GitHub's does.

The property under test beyond "it lands": the head branch is its author's, so
a push the author makes while the entry waits is adopted, never overwritten.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    Approval,
    MergeQueueAdmission,
    MergeQueueEntry,
    MergeQueueState,
    PullRequestState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import merge_queue_author_grace, merge_queue_loop
from loregarden.services.git.git_automation import StepResult, push_commit_as
from loregarden.services.merge_queue import QueueRefusal, retry
from loregarden.services.merge_queue_github import StagedPullRequest
from loregarden.services.merge_queue_pull_heads import pin_ref
from loregarden.services.merge_queue_reports import queue_card_title
from loregarden.services.merge_queue_requests import enqueue_pull_request
from sqlmodel import select
from tests.test_merge_queue_loop import (  # noqa: F401 - fixtures by name
    FakeGitHub,
    _check,
    _cycle,
    commit_file,
    git,
    github_fixture,
    origin_fixture,
    repo_fixture,
    session_fixture,
    workspace_fixture,
)

BRANCH = "claude/session-abc"
PR = 9


class AuthorsGitHub(FakeGitHub):
    """The loop's fake, plus comments and GitHub's ``refs/pull/N/head``."""

    def __init__(self, origin) -> None:
        super().__init__(origin)
        self.comments: list[tuple[int, str]] = []
        self.title = "Session work"
        self.body = ""

    def read_pull_request(self, number: int) -> StagedPullRequest:
        read = super().read_pull_request(number)
        return read.model_copy(update={"title": self.title, "body": self.body})

    def open(self, number: int, head_branch: str) -> None:
        super().open(number, head_branch)
        git(self.origin, "symbolic-ref", f"refs/pull/{number}/head", f"refs/heads/{head_branch}")

    def comment(self, number: int, body: str) -> str:
        self.comments.append((number, body))
        return ""


@pytest.fixture(name="authors")
def authors_fixture(origin, github):  # noqa: ARG001 - github patches delete_staging_ref
    return AuthorsGitHub(origin)


def _author_pushes(repo, name: str) -> str:
    """The author commits ``name`` on their branch and pushes it, as a session would."""
    sha = commit_file(repo, BRANCH, name, f"{name} by the author\n")
    git(repo, "push", "-q", "--force", "origin", f"{sha}:refs/heads/{BRANCH}")
    return sha


@pytest.fixture(name="opened")
def opened_fixture(repo, authors) -> str:
    git(repo, "branch", BRANCH, "main")
    head = _author_pushes(repo, "session.txt")
    authors.open(PR, BRANCH)
    return head


def _enqueue(session, workspace, authors):
    admission = enqueue_pull_request(session, workspace, PR, github=authors)
    assert admission.outcome is MergeQueueAdmission.ADMITTED, admission.detail
    return admission.entry


def _staged_files(repo, sha: str) -> set[str]:
    return set(git(repo, "ls-tree", "--name-only", sha).splitlines())


def test_a_pr_admitted_by_number_carries_no_ticket_and_lands_its_tested_tree(
    session, workspace, repo, origin, authors, opened
):
    entry = _enqueue(session, workspace, authors)
    assert (entry.ticket_id, entry.head_sha, entry.pr_head_branch) == (None, opened, BRANCH)

    _cycle(session, workspace, authors)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert git(origin, "rev-parse", f"refs/heads/{BRANCH}") == entry.staged_sha == entry.pushed_sha

    authors.pass_everything = True
    _cycle(session, workspace, authors)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED, entry.detail
    assert entry.landed_tree == entry.staged_tree
    assert "session.txt" in _staged_files(origin, "refs/heads/main")
    pinned = git(repo, "for-each-ref", "--format=%(refname)", pin_ref(PR))
    assert pinned == ""


def test_an_author_push_while_queued_is_staged_instead_of_overwritten(
    session, workspace, repo, origin, authors, opened
):
    entry = _enqueue(session, workspace, authors)
    newer = _author_pushes(repo, "afterthought.txt")

    _cycle(session, workspace, authors)
    session.refresh(entry)
    assert entry.state is MergeQueueState.QUEUED
    assert entry.head_sha == newer
    assert git(origin, "rev-parse", f"refs/heads/{BRANCH}") == newer, "the push was overwritten"

    _cycle(session, workspace, authors)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert {"session.txt", "afterthought.txt"} <= _staged_files(repo, entry.staged_sha)


def test_an_author_push_during_testing_restages_then_stages_that_push(
    session, workspace, repo, authors, opened
):
    entry = _enqueue(session, workspace, authors)
    _cycle(session, workspace, authors)
    session.refresh(entry)
    first_staged = entry.staged_sha
    newer = _author_pushes(repo, "review-fix.txt")

    _cycle(session, workspace, authors)  # the head moved: restage
    _cycle(session, workspace, authors)  # staging sees the author's push: adopt
    _cycle(session, workspace, authors)  # stage the adopted work
    session.refresh(entry)

    assert entry.head_sha == newer
    assert entry.state is MergeQueueState.TESTING
    assert entry.staged_sha != first_staged
    assert "review-fix.txt" in _staged_files(repo, entry.staged_sha)


def test_a_restage_after_main_moves_pushes_over_the_queues_own_commit(
    session, workspace, repo, authors, opened
):
    """`pushed_sha` survives a restage, so the queue's own commit is not read as the author's."""
    entry = _enqueue(session, workspace, authors)
    _cycle(session, workspace, authors)
    commit_file(repo, "main", "other.txt", "moved\n")
    git(repo, "push", "-q", "origin", "main")
    authors.pass_everything = True

    _cycle(session, workspace, authors)  # base moved: restage
    _cycle(session, workspace, authors)  # stage again on the new tip
    session.refresh(entry)

    assert entry.head_sha == opened
    assert entry.state is MergeQueueState.TESTING
    assert entry.attempts == 2


def _github_stops_following_the_branch(origin, at: str) -> None:
    """GitHub's ``refs/pull/N/head`` stuck at ``at`` while the branch moves on.

    Seen on laazer/loregarden#1270: the queue's push landed on the branch, but
    GitHub never synced the PR, so its pull ref kept naming the old head.
    """
    git(origin, "symbolic-ref", "-d", f"refs/pull/{PR}/head")
    git(origin, "update-ref", f"refs/pull/{PR}/head", at)


def test_a_restage_leases_on_the_branch_not_githubs_stale_pull_ref(
    session, workspace, repo, origin, authors, opened
):
    entry = _enqueue(session, workspace, authors)
    _cycle(session, workspace, authors)
    session.refresh(entry)
    _github_stops_following_the_branch(origin, at=opened)
    commit_file(repo, "main", "other.txt", "moved\n")
    git(repo, "push", "-q", "origin", "main")
    authors.pass_everything = True

    _cycle(session, workspace, authors)  # base moved: restage
    _cycle(session, workspace, authors)  # stage again, pushing over the queue's own commit
    session.refresh(entry)

    assert entry.state is MergeQueueState.TESTING, entry.detail
    assert entry.attempts == 2
    assert git(origin, "rev-parse", f"refs/heads/{BRANCH}") == entry.pushed_sha


def test_a_push_refused_by_its_lease_says_the_branch_moved(session, workspace, authors, opened):
    entry = _enqueue(session, workspace, authors)
    refused = StepResult("push", False, "! [rejected] x -> y (stale info)\nfailed to push")

    with patch.object(merge_queue_loop, "push_commit_as", return_value=refused):
        _cycle(session, workspace, authors)
    session.refresh(entry)

    assert entry.state is MergeQueueState.QUEUED
    assert entry.attempts == 1
    assert "moved after it was read" in entry.detail
    assert "stale info" in entry.detail


def test_a_pr_that_fails_is_told_on_the_pr_and_gets_one_card_only_after_its_grace(
    session, workspace, authors, opened
):
    entry = _enqueue(session, workspace, authors)
    _cycle(session, workspace, authors)
    session.refresh(entry)
    authors.checks[entry.staged_sha] = [_check("Server (Python)", "FAILURE")]

    _cycle(session, workspace, authors)
    session.refresh(entry)
    assert entry.state is MergeQueueState.FAILED
    assert session.exec(select(Approval)).all() == [], "its author was told on the PR"
    entry.state_changed_at = utcnow() - merge_queue_author_grace.GRACE
    session.add(entry)
    session.commit()
    merge_queue_author_grace.report_unanswered_author_stops(session)
    merge_queue_author_grace.report_unanswered_author_stops(session)

    cards = session.exec(select(Approval).where(Approval.title == queue_card_title(entry))).all()
    assert len(cards) == 1
    assert cards[0].ticket_id is None
    assert [number for number, _ in authors.comments] == [PR]
    assert "Server (Python)" in authors.comments[0][1]
    assert f"pr_number={PR}" in authors.comments[0][1]


def test_a_closed_pr_and_a_trees_publish_pr_are_refused(session, workspace, repo, authors, opened):
    authors.state[PR] = PullRequestState.CLOSED
    with pytest.raises(QueueRefusal, match="closed"):
        enqueue_pull_request(session, workspace, PR, github=authors)

    git(repo, "push", "-q", "origin", f"{opened}:refs/heads/publish/integration/lg-1")
    authors.open(PR + 1, "publish/integration/lg-1")
    with pytest.raises(QueueRefusal, match="by a ticket"):
        enqueue_pull_request(session, workspace, PR + 1, github=authors)


def test_a_pr_whose_head_cannot_be_fetched_is_refused_and_queues_nothing(
    session, workspace, origin, authors, opened
):
    git(origin, "symbolic-ref", "-d", f"refs/pull/{PR}/head")

    # Refused for the fetch, not mistaken for a head that moved while it was read.
    with pytest.raises(QueueRefusal, match="fetch"):
        enqueue_pull_request(session, workspace, PR, github=authors)

    assert session.exec(select(MergeQueueEntry)).all() == []


def test_a_push_between_the_read_and_the_fetch_is_refused_and_queues_nothing(
    session, workspace, repo, authors, opened
):
    """The fetched head must be the head GitHub reported, or the queue would test a
    commit nobody looked at under the PR's name."""
    read = authors.read_pull_request

    def read_then_author_pushes(number: int) -> StagedPullRequest:
        reported = read(number)
        _author_pushes(repo, "raced-read.txt")
        return reported

    with (
        patch.object(authors, "read_pull_request", side_effect=read_then_author_pushes),
        pytest.raises(QueueRefusal, match="moved"),
    ):
        enqueue_pull_request(session, workspace, PR, github=authors)

    assert session.exec(select(MergeQueueEntry)).all() == []


def test_a_push_leased_on_a_stale_head_is_refused(repo, origin, opened):
    newer = _author_pushes(repo, "raced.txt")

    pushed = push_commit_as(repo, BRANCH, git(repo, "rev-parse", "main"), lease=opened)

    assert not pushed.ok
    assert git(origin, "rev-parse", f"refs/heads/{BRANCH}") == newer


def test_a_push_a_pre_push_hook_refuses_says_what_the_hook_said(repo, opened):
    hooks = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-push"
    hook.write_text("#!/bin/sh\necho 'py-tests: 1 failed (fixture drift)'\nexit 1\n")
    hook.chmod(0o755)

    pushed = push_commit_as(repo, BRANCH, git(repo, "rev-parse", "main"), lease=opened)

    assert not pushed.ok
    assert "failed to push" in pushed.detail
    assert "py-tests: 1 failed (fixture drift)" in pushed.detail


def _conflicting_pr(repo) -> None:
    """The author's branch and main each rewrite `shared.txt`, so the PR conflicts."""
    _author_pushes(repo, "shared.txt")
    commit_file(repo, "main", "shared.txt", "shared.txt as main has it\n")
    git(repo, "push", "-q", "origin", "main")


def _author_resolves(repo) -> str:
    """The author merges main into their branch, keeps main's side, and pushes."""
    git(repo, "checkout", "-q", BRANCH)
    git(repo, "fetch", "-q", "origin", "main")
    git(repo, "merge", "-q", "-X", "theirs", "--no-edit", "origin/main")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "push", "-q", "--force", "origin", f"{sha}:refs/heads/{BRANCH}")
    return sha


def test_a_resolving_push_while_queued_is_adopted_before_the_stale_head_conflicts(
    session, workspace, repo, authors, opened
):
    """The author's head is read before the cut, not after it.

    It used to be read only after a clean cut, so a stale head that conflicted
    failed the entry before the queue ever looked at the push that fixed it.
    """
    _conflicting_pr(repo)
    entry = _enqueue(session, workspace, authors)
    resolved = _author_resolves(repo)

    _cycle(session, workspace, authors)
    session.refresh(entry)
    assert entry.state is MergeQueueState.QUEUED, entry.detail
    assert entry.head_sha == resolved

    _cycle(session, workspace, authors)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING, entry.detail


def test_a_retry_after_a_conflict_stages_the_push_that_resolved_it(
    session, workspace, repo, authors, opened
):
    """laazer/loregarden#879: a fix pushed after the failure, then a retry."""
    _conflicting_pr(repo)
    entry = _enqueue(session, workspace, authors)
    _cycle(session, workspace, authors)
    session.refresh(entry)
    assert entry.state is MergeQueueState.FAILED, entry.detail

    resolved = _author_resolves(repo)
    retry(session, entry.id)
    _cycle(session, workspace, authors)  # adopt the resolving push
    _cycle(session, workspace, authors)  # stage it
    session.refresh(entry)

    assert entry.head_sha == resolved
    assert entry.state is MergeQueueState.TESTING, entry.detail
