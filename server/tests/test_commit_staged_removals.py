"""A removal the stage already staged does not break the commit that follows.

`git add` of a pathspec matching nothing is fatal, not a no-op, and a path a
stage renamed or `git rm`-ed is exactly that: dirty in `git status`, absent from
both disk and the index. lg-carry-product-3279 blocked on
`pathspec '.lefthook/scripts/ts_git_diff.cjs' did not match any files` after its
implement stage renamed that gate script.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.services import own_tree_files
from loregarden.services.git.git_commit_push_service import (
    commit_all_dirty_in,
    commit_paths_in,
)
from loregarden.services.own_tree_files import excluding_own_files
from loregarden.services.staged_removal_blocks import blocks_from_an_unmatched_pathspec
from sqlmodel import Session
from tests.source_ast import PACKAGE
from tests.worktree_helpers import git, make_repo

_KEPT = "kept.py"
_RENAMED_FROM = ".lefthook/scripts/ts_git_diff.cjs"
_RENAMED_TO = ".lefthook/scripts/ts_gate_scope.cjs"


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path)
    (repo / _KEPT).write_text("VALUE = 1\n")
    (repo / _RENAMED_FROM).parent.mkdir(parents=True, exist_ok=True)
    (repo / _RENAMED_FROM).write_text("// the gate's diff reader\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a gate script and a source file")
    return repo


def _head_paths(repo: Path) -> set[str]:
    """What HEAD's tree holds. Not `show --name-only`: rename detection collapses
    a rename to its new path, so that cannot tell a recorded removal from a
    missing one."""
    listed = git(repo, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    return {path for path in listed.stdout.split("\0") if path}


def test_a_staged_rename_commits_both_halves(repo: Path):
    git(repo, "mv", _RENAMED_FROM, _RENAMED_TO)

    assert commit_all_dirty_in(repo, "rename the gate's diff reader") is True

    assert _RENAMED_TO in _head_paths(repo)
    assert _RENAMED_FROM not in _head_paths(repo)
    assert git(repo, "status", "--porcelain").stdout == ""


def test_a_staged_rename_beside_an_edit_commits_both(repo: Path):
    git(repo, "mv", _RENAMED_FROM, _RENAMED_TO)
    (repo / _KEPT).write_text("VALUE = 2\n")

    assert commit_all_dirty_in(repo, "rename the reader and edit the source") is True

    assert _RENAMED_TO in _head_paths(repo)
    assert _RENAMED_FROM not in _head_paths(repo)
    assert (repo / _KEPT).read_text() == "VALUE = 2\n"
    assert git(repo, "status", "--porcelain").stdout == ""


def test_a_staged_removal_alone_still_commits(repo: Path):
    git(repo, "rm", "-q", _RENAMED_FROM)

    assert commit_all_dirty_in(repo, "drop the gate's diff reader") is True

    assert _RENAMED_FROM not in _head_paths(repo)
    assert not (repo / _RENAMED_FROM).exists()


def test_an_unstaged_deletion_is_still_recorded(repo: Path):
    (repo / _RENAMED_FROM).unlink()

    assert commit_all_dirty_in(repo, "drop the gate's diff reader") is True

    assert _RENAMED_FROM not in _head_paths(repo)


def test_scoped_commit_names_the_old_path_of_a_staged_rename(repo: Path):
    git(repo, "mv", _RENAMED_FROM, _RENAMED_TO)

    committed = commit_paths_in(repo, "rename the gate's diff reader", [_RENAMED_FROM, _RENAMED_TO])

    assert committed is True
    assert _RENAMED_TO in _head_paths(repo)
    assert _RENAMED_FROM not in _head_paths(repo)


# ---- AC6: the class, not the instance --------------------------------------
#
# "`_add_and_commit` is the only pathspec-naming `git add` on an automated
# commit path" was a hand enumeration, done once, that nothing rechecks. A new
# pathspec-naming add on a commit path would reintroduce the defect silently.
# The census below is that enumeration, run every time the suite runs.


#: A function definition of either colour; an add can sit inside either.
_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _argv(call: ast.Call) -> list[ast.expr]:
    """The arguments a call hands git, as far as they are statically knowable.

    Three shapes are live in the package and all three must be read, because a
    census that silently skips one reports a clean tree it never looked at:
    `run_git(["add", …], cwd=…)`, `_git(repo, ["add", …])`, and
    `_git(repo, "add", "-A")`. A leading argument that is not a string literal
    is the repository, not a git word.
    """
    for arg in call.args:
        if isinstance(arg, ast.List):
            return list(arg.elts)
    words = list(call.args)
    while words and not (isinstance(words[0], ast.Constant) and isinstance(words[0].value, str)):
        words.pop(0)
    return words


def _is_flag(node: ast.expr) -> bool:
    """``node`` is a literal option (`-A`, `--all`), not a pathspec and not the `--` separator."""
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith("-")
        and node.value != "--"
    )


def _starred_call_to(node: ast.expr, name: str) -> bool:
    """``node`` is ``*name(...)`` — a starred call to the named helper."""
    return (
        isinstance(node, ast.Starred)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == name
    )


def _starred_name(node: ast.expr) -> str:
    """The name in ``*name``, or ``""`` when ``node`` is not that."""
    if isinstance(node, ast.Starred) and isinstance(node.value, ast.Name):
        return node.value.id
    return ""


def _subtracts_already_removed(function: _Function, variable: str) -> bool:
    """``variable`` is assigned in ``function`` from an expression calling `_already_removed`."""
    for node in ast.walk(function):
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == variable for target in node.targets
        ):
            continue
        called = {
            child.func.id
            for child in ast.walk(node.value)
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
        }
        if "_already_removed" in called:
            return True
    return False


def _git_runner_names(tree: ast.Module) -> set[str]:
    """What, in this module, runs a git command: `run_git` and anything forwarding to it.

    Not a hand-written list of callees — `py_git_subprocess_check.py` already
    forces every git subprocess through `run_git`, so a module either calls it
    or wraps it, and a new wrapper under a new name is found here rather than
    missed. A census keyed on the word `add` alone instead reads
    `section.get("add", 0)` as a git command.
    """
    runners = {"run_git"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        forwards = any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "run_git"
            for child in ast.walk(node)
        )
        if forwards:
            runners.add(node.name)
    return runners


def _add_sites(tree: ast.Module) -> list[tuple[int, ast.Call, _Function | None]]:
    """Every git call in ``tree`` whose first git word is `add`, with its enclosing function.

    `worktree add` and `remote add` are not staging adds: their first git word
    is `worktree` / `remote`, so they never enter this set.
    """
    runners = _git_runner_names(tree)
    enclosing: dict[int, _Function] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for child in ast.walk(node):
                enclosing.setdefault(id(child), node)
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not (isinstance(node.func, ast.Name) and node.func.id in runners):
            continue
        words = _argv(node)
        first = words[0] if words else None
        if isinstance(first, ast.Constant) and first.value == "add":
            sites.append((node.lineno, node, enclosing.get(id(node))))
    return sites


def _why_this_add_cannot_name_a_path_git_would_refuse(
    call: ast.Call, function: _Function | None
) -> str:
    """How this add is safe, or ``""`` when nothing accounts for it.

    Only three answers are accepted, and `add -A` alone is not one of them: the
    three `add -A` sites in the package do name pathspecs — `excluding_own_files`
    ends the command with `-- :/ :(top,exclude,glob)…`. They are safe because
    `:/` is the whole tree and cannot fail to match, not because they name
    nothing.
    """
    words = _argv(call)[1:]
    pathspecs = [word for word in words if not _is_flag(word)]
    if not pathspecs:
        return "names no pathspec at all"
    if all(_starred_call_to(word, "excluding_own_files") for word in pathspecs):
        return "whole tree (`:/`) less exclusions, which git cannot fail to match"
    separator_free = [
        word for word in pathspecs if not (isinstance(word, ast.Constant) and word.value == "--")
    ]
    named = {_starred_name(word) for word in separator_free}
    if function is not None and len(named) == 1 and "" not in named:
        variable = named.pop()
        if _subtracts_already_removed(function, variable):
            return f"`{variable}`, with `_already_removed` subtracted from it"
    return ""


#: The subtracting add this ticket's fix put in, named so the census cannot
#: report a clean tree after examining nothing: a census whose discovery broke
#: finds zero sites and passes, which is the defect it exists to catch wearing
#: the fix's own hat.
_SUBTRACTING_ADD = "services/git/git_commit_push_service.py"


def test_no_other_automated_commit_names_a_pathspec_without_subtracting_removals(
    package_trees: dict[Path, ast.Module],
):
    accounted: dict[str, str] = {}
    offenders: list[str] = []
    for path, tree in package_trees.items():
        relative = path.relative_to(PACKAGE).as_posix()
        for line, call, function in _add_sites(tree):
            why = _why_this_add_cannot_name_a_path_git_would_refuse(call, function)
            if why:
                accounted[f"{relative}:{line}"] = why
            else:
                offenders.append(
                    f"{relative}:{line} names a pathspec on an automated commit path "
                    "without subtracting the paths the index already records as gone; "
                    "route it through _add_and_commit, or `git add` of a staged rename's "
                    "old half will be fatal here too"
                )

    assert offenders == [], "\n".join(offenders)
    # The floor: a census that examined nothing is indistinguishable from one
    # that found nothing, so name what this one must have seen.
    assert any(
        site.startswith(_SUBTRACTING_ADD) and "_already_removed" in why
        for site, why in accounted.items()
    ), f"the census found no subtracting add in {_SUBTRACTING_ADD}; it examined {accounted}"
    assert len(accounted) >= 5, (
        f"the census found only {len(accounted)} git add call(s): {accounted}"
    )


# ---- AC7: the detector answers two ways ------------------------------------
#
# `blocks_from_an_unmatched_pathspec` is the re-entry half of this fix, and
# `tests/test_invariants.py` proves only that it is registered, uniquely named
# and points at a prevention test that exists. A detector that reports zero may
# have examined nothing, or may be reporting zero for every input — so both of
# its answers are pinned here, with a third input that kills the state filter.

#: git's own words, as `lg-carry-product-3279` carried them.
_GIT_REFUSED = "fatal: pathspec '.lefthook/scripts/ts_git_diff.cjs' did not match any files"
#: A block with a cause that is not this one.
_ANOTHER_REASON = "pytest failed: 3 tests in tests/test_commit_staged_removals.py"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session: Session) -> Workspace:
    workspace = Workspace(slug="removals", name="removals", repo_path="/nonexistent/removals")
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def _ticket(
    session: Session,
    workspace: Workspace,
    external_id: str,
    reason: str,
    state: TicketState = TicketState.BLOCKED,
) -> Ticket:
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=external_id,
        state=state,
        work_item_type=WorkItemType.TASK,
        blocking_issues=reason,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def test_the_detector_names_the_block_whose_reason_is_an_unmatched_pathspec(
    session: Session, workspace: Workspace
):
    """Both blocks are in the database at once, so a detector that flags every
    blocked ticket — or returns whichever row came back first — fails here
    rather than looking right on a one-row fixture."""
    refused = _ticket(session, workspace, "lg-carry-product-3279", _GIT_REFUSED)
    _ticket(session, workspace, "lg-carry-product-0000", _ANOTHER_REASON)

    violations = blocks_from_an_unmatched_pathspec(session)

    assert [violation.ticket_id for violation in violations] == [refused.id]
    assert violations[0].subject_id == refused.id
    assert "lg-carry-product-3279" in violations[0].detail
    assert "did not match any files" in violations[0].detail
    assert violations[0].entered_at == refused.updated_at


def test_the_detector_is_silent_for_a_block_with_another_reason(
    session: Session, workspace: Workspace
):
    _ticket(session, workspace, "lg-carry-product-0000", _ANOTHER_REASON)

    assert blocks_from_an_unmatched_pathspec(session) == []


def test_the_detector_ignores_a_ticket_that_is_not_blocked(session: Session, workspace: Workspace):
    """A stale reason on a ticket that has moved on is not a live block: drop
    the state filter and the invariant reports a defect for work in flight."""
    _ticket(
        session,
        workspace,
        "lg-carry-product-3279",
        _GIT_REFUSED,
        state=TicketState.IN_PROGRESS,
    )

    assert blocks_from_an_unmatched_pathspec(session) == []


def test_excluding_own_files_names_the_whole_tree_and_only_leaves_paths_out():
    """The census's own premise, which nothing else pins.

    Three `add -A` sites are called safe above because `excluding_own_files`
    ends their command with `-- :/ :(…exclude…)` — the whole tree, less paths.
    Were it ever to emit a NARROWING pathspec instead, those three adds could
    be handed a path git cannot match and the census would still call them
    safe, so the shape is asserted rather than assumed. `own_files` is patched
    because it is this function's input; the construction under test is the
    rest.
    """
    with mock.patch.object(own_tree_files, "own_files", return_value=frozenset({"a*b.md"})):
        args = excluding_own_files(Path("/nonexistent"))

    assert args[:2] == ["--", ":/"], f"the command no longer names the whole tree: {args}"
    assert all("exclude" in arg for arg in args[2:]), f"a pathspec that is not an exclusion: {args}"
