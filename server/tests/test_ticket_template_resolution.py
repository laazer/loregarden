"""A ticket's instance templates come from its own tree before the primary checkout.

The case this exists for: blobert's primary checkout is on main, and its
`.loregarden/instances.yaml` was committed only on an integration branch, so
every ticket in that tree named an instance nothing could resolve. The repos
here are real: a primary checkout WITHOUT the file, and the ticket's tree
(its integration branch, or a worktree of its own) WITH it.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.mcp.local_instance_tools import launch_for_run, list_for_run
from loregarden.models.domain import Ticket, WorkItemType, Workspace, Worktree
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.local_instances import get_instance_manager, get_template_source
from loregarden.services.tickets import ticket_template_file
from loregarden.services.tickets.ticket_template_file import TemplateFileCopy, _branch_copy
from loregarden.services.visual_qa_result import resolves_for_workspace
from loregarden.testing.factories import make_agent_run, make_ticket, make_workspace
from sqlmodel import Session
from tests.test_local_instance_tools import only_launcher_fixture  # noqa: F401 - fixture

SLUG = "blobish"
TEMPLATE = f"{SLUG}/editor"
ROOT_ID = "blobish-root-1"
INTEGRATION = f"integration/{ROOT_ID}"
TEMPLATE_TEXT = textwrap.dedent(
    f"""
    version: 1
    templates:
      - name: editor
        kind: server
        command: {json.dumps([sys.executable, "-m", "http.server", "{port}", "--bind", "{host}"])}
        health_path: /
    """
)


def _git(repo: Path, *args: str) -> None:
    result = run_git(list(args), cwd=repo, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"git {' '.join(args)} failed: {result.stderr}"


def _write_template(tree: Path) -> None:
    (tree / ".loregarden").mkdir(exist_ok=True)
    (tree / ".loregarden" / "instances.yaml").write_text(TEMPLATE_TEXT, encoding="utf-8")


@dataclass
class Tree:
    workspace: Workspace
    root: Ticket
    child: Ticket
    primary: Path


@pytest.fixture(name="tree")
def tree_fixture(db_session: Session, git_repo: Path) -> Tree:
    """A feature and its task, in a workspace whose primary checkout has no template file."""
    assert not (git_repo / ".loregarden" / "instances.yaml").exists()
    workspace = make_workspace(db_session, slug=SLUG, repo_path=str(git_repo))
    root = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id=ROOT_ID,
        work_item_type=WorkItemType.FEATURE,
    )
    child = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="blobish-task-2",
        parent_ticket_id=root.id,
    )
    return Tree(workspace=workspace, root=root, child=child, primary=git_repo)


@pytest.fixture(name="on_integration")
def on_integration_fixture(tree: Tree) -> Tree:
    """The template file committed on the tree's integration branch, and only there."""
    _git(tree.primary, "checkout", "-q", "-b", INTEGRATION)
    _write_template(tree.primary)
    _git(tree.primary, "add", "-A")
    _git(tree.primary, "commit", "-q", "-m", "declare the editor instance")
    _git(tree.primary, "checkout", "-q", "-")
    assert not (tree.primary / ".loregarden" / "instances.yaml").exists()
    return tree


@pytest.fixture(name="in_worktree")
def in_worktree_fixture(db_session: Session, tree: Tree, tmp_path: Path) -> Tree:
    """The child's own active worktree carries the file; no branch commits it."""
    checkout = tmp_path / "child-tree"
    _git(tree.primary, "worktree", "add", "-q", "-b", "ticket/blobish-task-2", str(checkout))
    _write_template(checkout)
    run = make_agent_run(db_session, workspace_id=tree.workspace.id, ticket_id=tree.child.id)
    db_session.add(
        Worktree(
            workspace_id=tree.workspace.id,
            agent_run_id=run.id,
            ticket_id=tree.child.id,
            worktree_path=str(checkout),
            branch="ticket/blobish-task-2",
        )
    )
    db_session.commit()
    return tree


@pytest.fixture(name="stop_launched")
def stop_launched_fixture(only_launcher: None) -> Iterator[None]:
    yield
    manager = get_instance_manager()
    for view in manager.list(SLUG).instances:
        manager.stop(view.id)


def _names(session: Session, workspace: Workspace, ticket: Ticket | None) -> set[str]:
    found = get_template_source().for_workspace(session, workspace, ticket)
    assert found.file_error == ""
    return {entry.qualified_name for entry in found.launchable()}


def test_a_ticket_resolves_the_file_its_integration_branch_commits(
    db_session: Session, on_integration: Tree
) -> None:
    tree = on_integration
    assert TEMPLATE not in _names(db_session, tree.workspace, None)
    assert TEMPLATE in _names(db_session, tree.workspace, tree.child)
    found = get_template_source().for_workspace(db_session, tree.workspace, tree.child)
    assert found.file_source == f"{INTEGRATION}:.loregarden/instances.yaml"
    assert resolves_for_workspace(db_session, tree.workspace, TEMPLATE, tree.child)


def test_a_ticket_resolves_the_file_in_its_own_worktree(
    db_session: Session, in_worktree: Tree
) -> None:
    tree = in_worktree
    assert TEMPLATE in _names(db_session, tree.workspace, tree.child)
    assert resolves_for_workspace(db_session, tree.workspace, TEMPLATE, tree.child)
    # The worktree is the child's, not its parent's: the root has no tree with the file.
    assert TEMPLATE not in _names(db_session, tree.workspace, tree.root)


def test_a_ticket_with_no_tree_resolves_from_the_primary_checkout(
    db_session: Session, tree: Tree
) -> None:
    _write_template(tree.primary)
    found = get_template_source().for_workspace(db_session, tree.workspace, tree.child)
    assert found.file_source == str(tree.primary / ".loregarden" / "instances.yaml")
    assert _names(db_session, tree.workspace, tree.child) == _names(
        db_session, tree.workspace, None
    )
    assert TEMPLATE in _names(db_session, tree.workspace, tree.child)


def test_a_ticket_whose_tree_lacks_the_file_falls_back_to_the_primary_checkout(
    db_session: Session, tree: Tree
) -> None:
    _git(tree.primary, "branch", INTEGRATION)  # the tree exists, without the file
    assert TEMPLATE not in _names(db_session, tree.workspace, tree.child)
    _write_template(tree.primary)
    assert TEMPLATE in _names(db_session, tree.workspace, tree.child)


@pytest.mark.parametrize("ref", ["refs/remotes/origin/main", "refs/heads/main"])
def test_a_file_on_the_base_is_found_while_the_checkout_is_on_another_branch(
    db_session: Session, tree: Tree, ref: str
) -> None:
    """lmkr-proof-three-33, 2026-12-23: the file was on the base, the checkout elsewhere."""
    _git(tree.primary, "branch", INTEGRATION)  # the tree was cut before the file landed
    _git(tree.primary, "checkout", "-q", "-b", "someones-feature")
    _write_template(tree.primary)
    _git(tree.primary, "add", "-A")
    _git(tree.primary, "commit", "-q", "-m", "declare the editor instance")
    _git(tree.primary, "update-ref", ref, "HEAD")
    _git(tree.primary, "reset", "-q", "--hard", "HEAD~1")
    assert not (tree.primary / ".loregarden" / "instances.yaml").exists()

    with patch.object(ticket_template_file, "base_branch", return_value="main"):
        for ticket in (tree.child, None):
            assert TEMPLATE in _names(db_session, tree.workspace, ticket)
        found = get_template_source().for_workspace(db_session, tree.workspace, tree.child)
    name = ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")
    assert found.file_source == f"{name}:.loregarden/instances.yaml"
    assert found.file_exists


def test_a_runs_listing_and_launch_use_its_tickets_tree(
    db_session: Session, on_integration: Tree, stop_launched: None
) -> None:
    tree = on_integration
    run = make_agent_run(db_session, workspace_id=tree.workspace.id, ticket_id=tree.child.id)

    def listed(run_id: str) -> set[str]:
        reply = json.loads(list_for_run(db_session, None, {}, orchestrated=True, run_id=run_id))
        assert reply["ok"], reply
        return {template["name"] for template in reply["templates"]}

    assert TEMPLATE not in listed("")
    assert TEMPLATE in listed(run.id)

    arguments = {"template": TEMPLATE, "params": {"worktree": str(tree.primary.resolve())}}
    refused = json.loads(launch_for_run(db_session, None, arguments, orchestrated=False, run_id=""))
    assert (refused["ok"], refused["error_kind"]) == (False, "unknown_template"), refused
    launched = json.loads(
        launch_for_run(db_session, None, arguments, orchestrated=True, run_id=run.id)
    )
    assert launched["ok"], launched
    assert launched["instance"]["project"] == SLUG


# _branch_copy, the branch half of the lookup: absent is None (the primary
# checkout answers), present-but-unreadable is an error the caller shows.

LOCATION = f"{INTEGRATION}:.loregarden/instances.yaml"


def test_a_branch_copy_reads_the_committed_file(on_integration: Tree) -> None:
    assert _branch_copy(on_integration.primary, INTEGRATION) == TemplateFileCopy(
        location=LOCATION, text=TEMPLATE_TEXT
    )


def test_a_branch_that_is_not_there_has_no_copy_and_is_not_a_warning(
    tree: Tree, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=ticket_template_file.__name__):
        assert _branch_copy(tree.primary, INTEGRATION) is None
    assert caplog.records == []


def test_a_branch_without_the_file_has_no_copy(tree: Tree) -> None:
    _git(tree.primary, "branch", INTEGRATION)
    assert _branch_copy(tree.primary, INTEGRATION) is None


def test_a_directory_that_is_no_repository_has_no_copy_and_says_why(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=ticket_template_file.__name__):
        assert _branch_copy(tmp_path, INTEGRATION) is None
    [said] = [record.getMessage() for record in caplog.records]
    assert f"could not look for refs/heads/{INTEGRATION} in {tmp_path}" in said


def _answers(*steps: object):
    """A stand-in for git: each call returns (or raises) the next step."""
    queue = list(steps)

    def git(_repo: Path, *_args: str) -> subprocess.CompletedProcess[str]:
        step = queue.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    return git


def _done(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], returncode, stdout=stdout, stderr=stderr)


@pytest.mark.parametrize(
    ("steps", "error"),
    [
        ([_done(0), _done(128, stderr="bad object")], f"cannot list {LOCATION}: bad object"),
        (
            [
                _done(0),
                _done(0, stdout=".loregarden/instances.yaml\n"),
                _done(128, stderr="corrupt"),
            ],
            f"cannot read {LOCATION}: corrupt",
        ),
    ],
)
def test_a_committed_file_git_cannot_read_is_an_error_not_absent(
    monkeypatch: pytest.MonkeyPatch, steps: list, error: str
) -> None:
    monkeypatch.setattr(ticket_template_file, "_git", _answers(*steps))
    assert _branch_copy(Path("/repo"), INTEGRATION) == TemplateFileCopy(
        location=LOCATION, error=error
    )


def test_git_that_will_not_start_has_no_copy_and_says_why(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ticket_template_file, "_git", _answers(FileNotFoundError("git")))
    with caplog.at_level(logging.WARNING, logger=ticket_template_file.__name__):
        assert _branch_copy(Path("/repo"), INTEGRATION) is None
    assert ["git could not run in /repo" in record.getMessage() for record in caplog.records] == [
        True
    ]
