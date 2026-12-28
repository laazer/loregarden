"""Every writer that moves an integration branch leaves its tree delivered or carded.

`landed_work_reaches_the_base` re-entered through writers its guard test never
drove: in December `target_branch.refresh`, the merge turn and
`integration_branch_repair` each moved a tree's tip and started no publish
(about 52 of 90 passes), because only the landing scheduled one. Since #1529 the
publish belongs to the move itself (`integration_branch_moves`), so no writer
has to remember it. This file holds that to every writer:

* a census reads every `mover(...)` and `move_integration_branch(...)` call in
  the package, so a new writer fails here until it is given a case below;
* each writer that can leave landed work unpublished is driven through its own
  entry point, on a tree whose landed work was never published and whose base
  has moved, and must end with the tree published or carded.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services.git import git_automation
from loregarden.services.integration_branch_moves import mover
from loregarden.services.integration_branch_repair import repair_integration_branch
from loregarden.services.landing import land_before_done
from loregarden.services.target_branch import resolve_target_branch
from loregarden.services.unpublished_trees import unpublished_trees
from sqlmodel import Session
from tests.tree_publish_helpers import (
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    repo_with_remote,
    tree_with_child_branch,
)
from tests.tree_publish_helpers import (
    pending_publish_cards as _cards,
)
from tests.worktree_helpers import commit_on, git, make_tree_ticket

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
MOVE_CALLS = {"mover", "move_integration_branch"}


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
    return make_workspace(session, repo, "branch-movers")


def _writers_in_the_package() -> set[str]:
    """The `writer=` of every call that moves an integration branch."""
    found: set[str] = set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in MOVE_CALLS:
                continue
            for keyword in node.keywords:
                if keyword.arg == "writer" and isinstance(keyword.value, ast.Constant):
                    found.add(keyword.value.value)
    return found


# --- the writers, each driven through its own entry point --------------------------------


def _base_moved(repo: Path) -> None:
    commit_on(repo, "main", "base-moved.txt", "another tree published\n")
    git(repo, "push", "-q", "origin", "main")


def _refresh(session, workspace, repo, ms, branch) -> None:
    """A second ticket in the tree is cut, which brings the branch up to the base."""
    _base_moved(repo)
    sibling = make_tree_ticket(session, workspace, "ms-c2", parent=ms)
    assert resolve_target_branch(session, sibling, workspace, repo_root=repo) == branch


def _repair(session, workspace, repo, ms, branch) -> None:
    """Triage's "repair the integration branch" action."""
    _base_moved(repo)
    repair_integration_branch(session, ms)


def _merge_turn(session, workspace, repo, ms, branch) -> None:
    """The merge turn's move, after its agent resolved base and branch in a worktree.

    The agent turn itself is not driven: it is a subprocess, and what it hands
    the move is a merge commit, built here by plumbing with a file of its own,
    as a resolution writes.
    """
    _base_moved(repo)
    old = git(repo, "rev-parse", branch).stdout.strip()
    tree = git(repo, "merge-tree", "--write-tree", branch, "main").stdout.splitlines()[0]
    merge = git(repo, "commit-tree", tree, "-p", old, "-p", "main", "-m", "resolved").stdout
    move = mover(
        session,
        workspace,
        writer="integration_merge_agent.merge_turn",
        why="merge main (test)",
        repo_root=repo,
    )
    assert move(branch, merge.strip(), old) == ""


def _landing(session, workspace, repo, ms, branch) -> None:
    """A second child lands through the real landing path."""
    child = make_tree_ticket(session, workspace, "ms-c2", parent=ms)
    resolve_target_branch(session, child, workspace, repo_root=repo)
    git(repo, "branch", child.branch, branch)
    commit_on(repo, child.branch, "c2.txt", "second child\n")
    assert land_before_done(session, child, mock.Mock(), [], stage_key="done")


#: writer -> how it is driven, or why it cannot leave landed work unpublished.
DRIVEN = {
    "target_branch.refresh": _refresh,
    "integration_branch_repair.repair": _repair,
    "integration_merge_agent.merge_turn": _merge_turn,
    "land_ticket.land": _landing,
}
NOTHING_TO_PUBLISH = {
    # A creation is the base itself; `move_integration_branch` skips it.
    "land_ticket.create": "creates the branch at its base",
    "target_branch.create": "creates the branch at its base",
    # A deletion leaves no tip; the branch's landings are kept by the landing guard.
    "branch_triage_service.delete_branch": "deletes the branch",
    # The publish's own fold: it is the delivery, under `publish_in_flight`.
    "publish_tree.fold": "is the publish",
}


def test_every_writer_in_the_package_has_a_case():
    """A new writer fails here until it is driven below or says why it needs no publish."""
    assert _writers_in_the_package() == set(DRIVEN) | set(NOTHING_TO_PUBLISH)


@pytest.mark.parametrize("writer", list(DRIVEN))
def test_every_branch_mover_leaves_its_tree_delivered_or_carded(session, workspace, repo, writer):
    """The guard for `landed_work_reaches_the_base`: each writer, through its own entry
    point, on a tree whose landed work was never published."""
    if writer == "land_ticket.land":
        ms, _, branch = tree_with_child_branch(session, workspace, repo)
    else:
        ms, _, branch = landed_tree(session, workspace, repo)
        assert [t.root.id for t in unpublished_trees(session)] == [ms.id], "setup: unpublished"
    before = git(repo, "rev-parse", branch).stdout.strip()

    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        DRIVEN[writer](session, workspace, repo, ms, branch)

    after = git(repo, "rev-parse", branch).stdout.strip()
    assert after != before, f"setup: {writer} must have moved {branch}"
    session.expire_all()
    assert unpublished_trees(session) == []
    session.refresh(ms)
    assert ms.landed_sha == after or _cards(session, ms), "neither published nor carded"
