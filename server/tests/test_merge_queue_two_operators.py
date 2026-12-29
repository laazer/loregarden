"""Two people's queues on one repository: neither may undo or outrun the other.

Each person runs their own loregarden, with its own database and its own clone;
GitHub is the only thing they share. Here that is two workspaces on two clones
of one origin. Everything else is `test_merge_queue_local_checks`'s harness.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import MergeQueueState, Workspace
from loregarden.services import merge_checks_runner
from loregarden.services.merge_queue import retry
from tests.test_merge_queue_local_checks import (  # noqa: F401 - fixtures by name
    _declare,
    _shell,
    capacity_fixture,
    spawned_fixture,
)
from tests.test_merge_queue_pull_requests import (  # noqa: F401 - fixtures by name
    BRANCH,
    _author_pushes,
    _cycle,
    _enqueue,
    authors_fixture,
    git,
    github_fixture,
    opened_fixture,
    origin_fixture,
    repo_fixture,
    session_fixture,
    workspace_fixture,
)

#: More cycles than either queue needs to settle.
SETTLED = 8


@pytest.fixture(name="declared")
def declared_fixture(repo, authors, opened):  # noqa: ARG001 - the PR exists first
    _declare(repo, "checks:\n" + _shell("Suite", "test -f session.txt"))


@pytest.fixture(name="teammate")
def teammate_fixture(session, workspace, origin, declared):  # noqa: ARG001 - cloned after it
    clone = origin.parent / "teammate"
    git(origin.parent, "clone", "-q", str(origin), str(clone))
    git(clone, "config", "user.email", "teammate@example.com")
    git(clone, "config", "user.name", "Teammate")
    git(clone, "config", "commit.gpgsign", "false")
    ws = Workspace(
        slug="teammate",
        name="teammate",
        repo_path=str(clone),
        workflow_template_id=workspace.workflow_template_id,
    )
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _take_turns(session, authors, *workspaces) -> None:
    for _ in range(SETTLED):
        for each in workspaces:
            _cycle(session, each, authors)


def test_two_queues_holding_one_pr_test_the_same_commit_and_land_it_once(
    session, workspace, teammate, origin, authors, spawned
):
    ours = _enqueue(session, workspace, authors)
    theirs = _enqueue(session, teammate, authors)

    _take_turns(session, authors, workspace, teammate)
    session.refresh(ours)
    session.refresh(theirs)
    assert (ours.state, theirs.state) == (MergeQueueState.TESTING, MergeQueueState.TESTING)
    assert ours.staged_sha == theirs.staged_sha == git(origin, "rev-parse", f"refs/heads/{BRANCH}")
    assert [run.path.name for run in spawned if run.path.name == ours.staged_sha] == [
        ours.staged_sha,
        ours.staged_sha,
    ], "each machine tests it once"

    merge_checks_runner.run_checks(spawned[-1])
    _take_turns(session, authors, workspace, teammate)
    session.refresh(ours)
    session.refresh(theirs)
    assert (ours.state, theirs.state) == (MergeQueueState.MERGED, MergeQueueState.MERGED)
    assert len(authors.merges) == 1


def test_an_authors_push_still_reaches_both_queues(
    session, workspace, teammate, repo, authors, spawned
):
    ours = _enqueue(session, workspace, authors)
    theirs = _enqueue(session, teammate, authors)
    _take_turns(session, authors, workspace, teammate)
    _author_pushes(repo, "review-fix.txt")

    _take_turns(session, authors, workspace, teammate)
    session.refresh(ours)
    session.refresh(theirs)
    assert ours.staged_sha == theirs.staged_sha != ""
    assert "review-fix.txt" in git(repo, "ls-tree", "--name-only", ours.staged_sha)


def test_a_retry_tests_a_new_commit_not_the_one_that_failed_here(
    session, workspace, teammate, repo, authors, spawned
):
    theirs = _enqueue(session, teammate, authors)
    _cycle(session, teammate, authors)
    ours = _enqueue(session, workspace, authors)
    _take_turns(session, authors, workspace)
    session.refresh(ours)
    session.refresh(theirs)
    shared = ours.staged_sha
    assert shared == theirs.staged_sha
    [run] = [run for run in spawned if run.path.name == shared]
    report = run.report()
    report.checks[0].state = merge_checks_runner.CheckState.FAILED
    with_failure = report.model_copy(update={"phase": merge_checks_runner.RunPhase.FINISHED})
    run.write_report(with_failure)
    _cycle(session, workspace, authors)
    session.refresh(ours)
    assert ours.state is MergeQueueState.FAILED

    retry(session, ours.id)
    _cycle(session, workspace, authors)
    session.refresh(ours)
    assert ours.state is MergeQueueState.TESTING
    assert ours.staged_sha != shared
