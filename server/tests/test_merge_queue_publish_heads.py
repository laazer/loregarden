"""What staging a tree does with commits on its PR head (lg-carry-product-3526).

A tree's PR head, ``publish/<branch>``, is a ref loregarden writes, so staging
replaces it. What it must do is say when that drops somebody's commit, read from
GitHub, and never stop the queue over it: #1704 held five entries for six hours
on a stale local branch of the same name.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import MergeQueueState
from loregarden.services import merge_queue_loop
from tests.test_merge_queue_loop import (  # noqa: F401 - fixtures, found by name
    ENTRY_BRANCH,
    ENTRY_PR,
    _cycle,
    _move_main,
    _staged_names,
    commit_file,
    entry_fixture,
    git,
    github_fixture,
    origin_fixture,
    repo_fixture,
    session_fixture,
    workspace_fixture,
)

PUBLISH = f"publish/{ENTRY_BRANCH}"


def _push_onto_publish(repo, name: str) -> str:
    """Someone commits ``name`` onto the PR head on GitHub; no local branch is left."""
    git(repo, "branch", "elsewhere", f"refs/heads/{ENTRY_BRANCH}")
    sha = commit_file(repo, "elsewhere", name, "theirs\n")
    git(repo, "push", "-q", "-f", "origin", f"{sha}:refs/heads/{PUBLISH}")
    git(repo, "branch", "-D", "elsewhere")
    return sha


def _recut(repo, *, parent: str) -> str:
    """The publisher's cut: the branch's tree as one commit on ``parent``, pushed."""
    cut = git(repo, "commit-tree", f"{ENTRY_BRANCH}^{{tree}}", "-p", parent, "-m", "lg-1: cut")
    git(repo, "push", "-q", "-f", "origin", f"{cut}:refs/heads/{PUBLISH}")
    return cut


def test_a_leftover_local_branch_named_like_the_pr_head_does_not_hold_the_entry(
    session, workspace, repo, github, entry
):
    git(repo, "branch", PUBLISH, "main")
    leftover = commit_file(repo, PUBLISH, "leftover.txt", "weeks old\n")

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TESTING, entry.detail
    assert leftover[:7] not in entry.detail and "overwrites" not in entry.detail


def test_a_commit_only_the_pr_head_has_is_reported_and_staging_goes_on(
    session, workspace, repo, github, entry, caplog
):
    theirs = _push_onto_publish(repo, "head-only.txt")
    admitted = entry.head_sha

    with caplog.at_level(logging.WARNING, logger=merge_queue_loop.logger.name):
        report = _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TESTING, entry.detail
    assert entry.head_sha == admitted
    assert "head-only.txt" not in _staged_names(repo, entry.staged_sha)
    named = f"{theirs[:7]} head-only.txt on elsewhere"
    assert named in entry.detail
    assert any(named in action and f"#{ENTRY_PR}" in action for action in report.actions)
    assert any(named in record.getMessage() for record in caplog.records)


def test_a_commit_made_on_a_newer_base_is_reported_without_the_bases_own(
    session, workspace, repo, github, entry
):
    _move_main(repo, "unrelated.txt")
    git(repo, "branch", "elsewhere", "main")
    theirs = commit_file(repo, "elsewhere", "head-only.txt", "theirs\n")
    git(repo, "push", "-q", "-f", "origin", f"{theirs}:refs/heads/{PUBLISH}")

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert f": {theirs[:7]} head-only.txt on elsewhere" in entry.detail
    assert "unrelated.txt" not in entry.detail


def test_a_recorded_cut_on_a_newer_base_is_not_reported_nor_the_base_under_it(
    session, workspace, repo, github, entry
):
    moved = _move_main(repo, "unrelated.txt")
    entry.admitted_head_sha = _recut(repo, parent=moved)
    session.add(entry)
    session.commit()

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TESTING, entry.detail
    assert "overwrites" not in entry.detail


def test_the_queues_own_staged_commit_is_not_reported_when_it_restages(
    session, workspace, repo, github, entry
):
    _cycle(session, workspace, github)
    session.refresh(entry)
    first = entry.staged_sha
    _move_main(repo, "unrelated.txt")
    github.pass_everything = True

    for _ in range(3):
        _cycle(session, workspace, github)
        session.refresh(entry)
        if entry.staged_sha not in ("", first):
            break

    assert entry.staged_sha not in ("", first), entry.detail
    assert "overwrites" not in entry.detail


def test_a_recorded_cut_pruned_from_the_repository_does_not_stop_the_comparison(
    session, workspace, repo, github, entry
):
    entry.admitted_head_sha = "d" * 40
    session.add(entry)
    session.commit()

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TESTING, entry.detail


def test_a_pr_head_that_cannot_be_read_is_held_with_the_attempt_counted(
    session, workspace, origin, github, entry
):
    """Counted, so it ends in FAILED with a card and the entries behind it run."""
    git(origin, "update-ref", "-d", f"refs/heads/{PUBLISH}")

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.QUEUED
    assert entry.attempts == 1
    assert PUBLISH in entry.detail and "could not fetch" in entry.detail
