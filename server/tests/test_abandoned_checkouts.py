"""An abandoned checkout of an integration branch no longer keeps the branch from moving.

blob-procedural-sdf-14, 2026-12-28: a merge left half finished in October still had
the branch checked out. Four merge turns resolved the conflict and were each
thrown away at the move, because the checkout was only asked about after the
agent had run and nothing ever cleared it.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import BlockKind
from loregarden.services import abandoned_checkouts, integration_merge_agent
from loregarden.services.abandoned_checkouts import (
    CHECKOUT_PARK_IDLE_HOURS,
    PARKED_PREFIX,
    free_branch,
)
from loregarden.services.integration_branch_moves import move_integration_branch
from loregarden.services.target_branch import IntegrationConflictError
from tests.integration_merge_tree import BRANCH, Tree, build_merge_tree
from tests.worktree_helpers import commit_on, git


@pytest.fixture
def tree(isolated_db, tmp_path: Path):
    yield from build_merge_tree(isolated_db, tmp_path)


@pytest.fixture(name="processes", autouse=True)
def processes_fixture():
    with mock.patch.object(abandoned_checkouts, "list_process_cwds", return_value=[]) as cwds:
        yield cwds


@pytest.fixture(name="abandoned")
def abandoned_fixture(tree: Tree, tmp_path: Path) -> Path:
    """A linked worktree on the integration branch, mid-merge, with a staged edit."""
    path = tmp_path / "old-merge"
    git(tree.repo, "worktree", "add", "-q", "--force", str(path), BRANCH)
    git(tree.repo, "branch", "other", f"{BRANCH}~1")
    other = commit_on(tree.repo, "other", "incoming.txt", "incoming\n")
    git(path, "merge", "--no-ff", "--no-commit", other)
    (path / "seed.txt").write_text("someone's edit\n")
    git(path, "add", "seed.txt")
    assert _state(path)[1], "the fixture is not mid-merge"
    return path


@pytest.fixture(name="idle")
def idle_fixture(abandoned: Path):
    """The clock, moved past the window: every file in the checkout is that old."""
    later = time.time() + (CHECKOUT_PARK_IDLE_HOURS + 1) * 3600
    with mock.patch.object(abandoned_checkouts.time, "time", return_value=later):
        yield later


def _state(path: Path) -> tuple[str, str, str]:
    """What parking must not touch: status, the merge in progress, the staged diff."""
    return (
        git(path, "status", "--porcelain").stdout,
        git(path, "rev-parse", "MERGE_HEAD").stdout,
        git(path, "diff", "--cached").stdout,
    )


def _on(path: Path) -> str:
    return git(path, "symbolic-ref", "--short", "HEAD").stdout.strip()


def _resolving(*_args, tree: Path, **_kwargs) -> str:
    (tree / "shared.txt").write_text("branch side\nmain side\n")
    git(tree, "add", "shared.txt")
    return "Kept both sides."


def test_a_merge_turn_lands_past_an_abandoned_checkout_and_keeps_its_work(
    tree: Tree, abandoned: Path, idle
):
    before, tip = _state(abandoned), tree.tip

    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_resolving) as turn:
        assert tree.resolve() == BRANCH

    assert turn.call_count == 1
    git(tree.repo, "merge-base", "--is-ancestor", "main", BRANCH)
    assert _on(abandoned).startswith(f"{PARKED_PREFIX}old-merge-")
    assert git(abandoned, "rev-parse", "HEAD").stdout.strip() == tip
    assert _state(abandoned) == before, "parking changed the checkout's own work"


def test_a_move_that_needs_no_agent_is_freed_too(tree: Tree, abandoned: Path, idle):
    before, tip = _state(abandoned), tree.tip
    git(tree.repo, "branch", "ahead", tip)
    ahead = commit_on(tree.repo, "ahead", "later.txt", "later\n")

    move_integration_branch(
        tree.session, tree.workspace, BRANCH, ahead, "land", writer="t.move", expected=tip
    )

    assert tree.tip == ahead
    assert _on(abandoned).startswith(PARKED_PREFIX)
    assert _state(abandoned) == before


def test_a_checkout_in_use_is_found_before_an_agent_is_paid_for(tree: Tree, abandoned: Path):
    tip = tree.tip
    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_resolving) as turn:
        with pytest.raises(IntegrationConflictError, match="old-merge"):
            tree.resolve()

    assert turn.call_count == 0, "a turn ran whose result the branch could not take"
    assert tree.tip == tip
    run = tree.run()
    assert run.failure_kind is BlockKind.HARNESS, "the wait must not spend an attempt"
    assert "used in the last" in run.stderr


def test_a_checkout_someone_is_using_is_left_alone(tree: Tree, abandoned: Path, idle, processes):
    processes.return_value = [("42", "godot", abandoned.resolve() / "sub")]
    assert "in use by godot (pid 42)" in free_branch(tree.repo, BRANCH)

    processes.return_value = None
    assert "could not be listed" in free_branch(tree.repo, BRANCH)

    processes.return_value = []
    os.utime(abandoned / "seed.txt", (idle, idle))
    assert "used in the last" in free_branch(tree.repo, BRANCH), "a fresh edit is use"
    assert _on(abandoned) == BRANCH


def test_the_main_checkout_and_a_ticket_branch_are_never_parked(
    tree: Tree, tmp_path: Path, monkeypatch
):
    later = time.time() + (CHECKOUT_PARK_IDLE_HOURS + 1) * 3600
    monkeypatch.setattr(abandoned_checkouts.time, "time", lambda: later)

    ticket = tmp_path / "ticket"
    git(tree.repo, "worktree", "add", "-q", "-b", "loregarden/tk", str(ticket), "main")
    (ticket / "seed.txt").write_text("the ticket's work\n")
    assert "only a checkout of an integration branch" in free_branch(tree.repo, "loregarden/tk")
    assert _on(ticket) == "loregarden/tk"

    git(tree.repo, "checkout", "-q", BRANCH)
    (tree.repo / "seed.txt").write_text("a person's work\n")
    assert "main checkout" in free_branch(tree.repo, BRANCH)
    assert _on(tree.repo) == BRANCH


def test_a_clean_checkout_stays_on_its_branch(tree: Tree, tmp_path: Path):
    """It is no obstacle: the move brings it along."""
    path = tmp_path / "clean"
    git(tree.repo, "worktree", "add", "-q", "--force", str(path), BRANCH)

    assert free_branch(tree.repo, BRANCH) == ""
    assert _on(path) == BRANCH
