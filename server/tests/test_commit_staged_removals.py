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
from typing import NamedTuple
from unittest import mock

_ASSIGN_NODES = (ast.Assign, ast.AnnAssign)
_SEQUENCE_NODES = (ast.Tuple, ast.List)
_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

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


#: Git's own global flags that swallow the following word, so the subcommand is
#: not simply "the first word not starting with `-`": `run_git(["-c", "x=y",
#: "add", ...])` has `x=y` in that position. `workspace_github.py:209,252`
#: already spell exactly this shape with `*PUSH_CREDENTIAL_CONFIG`.
_GLOBAL_FLAGS_TAKING_A_VALUE = frozenset(
    {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"}
)


class _Unreadable:
    """An argv element this census could not resolve to a literal.

    Distinct from a pathspec it resolved and judged: an element it cannot read
    is a thing it did not examine, and the two must not share an answer.
    """


class _Forwarded:
    """The command position holds one of the enclosing function's parameters.

    This call names no pathspec of its own — it is a wrapper passing on argv it
    was given, and its CALLERS are the real sites. A separate answer from
    `_Unreadable` on purpose: conflating the two is what made the wrapper scan
    swallow the package, because every call with no readable command argument
    then looked like a wrapper.
    """


UNREADABLE = _Unreadable()
FORWARDED = _Forwarded()


def _literal(node: ast.expr) -> str | None:
    """``node`` as the string it literally is, or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _constant_sequence(name: str, module: ast.Module) -> list[ast.expr] | None:
    """The elements of a module-level tuple/list of literals called ``name``.

    `*PUSH_CREDENTIAL_CONFIG` is a starred name whose elements are known at the
    module level; a census that treats it as opaque loses the subcommand
    sitting right after it.
    """
    for node in module.body:
        if not isinstance(node, _ASSIGN_NODES):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(target, ast.Name) and target.id == name for target in targets):
            continue
        value = node.value
        if isinstance(value, _SEQUENCE_NODES):
            return list(value.elts)
    return None


def _expand(elements: list[ast.expr], module: ast.Module) -> list[ast.expr | _Unreadable]:
    """``elements`` with each `*CONSTANT` of literals spliced in place.

    A starred name that is not a module-level literal sequence stays whatever it
    was: `*to_add` is a pathspec the classifier reads, not something to expand.
    """
    expanded: list[ast.expr | _Unreadable] = []
    for element in elements:
        spliced = None
        if isinstance(element, ast.Starred) and isinstance(element.value, ast.Name):
            spliced = _constant_sequence(element.value.id, module)
        expanded.extend(spliced if spliced is not None else [element])
    return expanded


def _assigned_list(name: str, function: _Function | None) -> list[ast.expr] | None:
    """The list literal ``name`` is assigned in ``function``, when it is assigned one once.

    `argv = ["add", …]` then `run_git(argv, …)` is a spelling the package already
    uses for other subcommands, and reading only the call site misses it.
    """
    if function is None:
        return None
    found: list[list[ast.expr]] = []
    for node in ast.walk(function):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            continue
        found.append(_branches_agreeing_on_the_subcommand(node.value))
    if not found or not all(found):
        return None
    subcommands = {_literal(words[0]) for words in found}
    if len(subcommands) != 1 or None in subcommands:
        return None
    return found[0]


def _branches_agreeing_on_the_subcommand(value: ast.expr) -> list[ast.expr]:
    """``value`` as argv words, reading a conditional whose branches agree.

    `args = ["checkout", "-b", b, p] if p else ["checkout", "-b", b]`
    (git_branch.py:300) and the `worktree add` pair at worktree_service.py:440
    are both live. Either branch answers "which subcommand" when both name the
    same one; when they disagree, this reads nothing and the call is treated as
    unreadable rather than guessed at.
    """
    if isinstance(value, ast.List):
        return list(value.elts)
    if isinstance(value, ast.IfExp):
        sides = [value.body, value.orelse]
        if all(isinstance(side, ast.List) and side.elts for side in sides):
            first = {_literal(side.elts[0]) for side in sides}
            if len(first) == 1 and None not in first:
                return list(value.body.elts)
    return []


def _is_parameter(name: str, function: _Function | None) -> bool:
    """``name`` is an argument of ``function``, so its value comes from a caller.

    A wrapper forwarding its own parameter (`run_git(args, cwd=…)`, live at
    `chat_publish.py:218` and `worktree_snapshot.py:65`) names no pathspec
    itself — its CALLERS do, and they are examined because the wrapper is in the
    package-wide runner set.
    """
    if function is None:
        return False
    spec = function.args
    named = [*spec.posonlyargs, *spec.args, *spec.kwonlyargs]
    for extra in (spec.vararg, spec.kwarg):
        if extra is not None:
            named.append(extra)
    return any(argument.arg == name for argument in named)


def _argv(
    call: ast.Call, module: ast.Module, function: _Function | None
) -> list[ast.expr | _Unreadable] | _Forwarded | None:
    """The words ``call`` hands git; `FORWARDED` when it passes on a caller's argv.

    None means no command argument is there to read at all, which is not a git
    command line in any shape this package writes.

    Every shape the package uses is read, because a census that skips one
    reports a clean tree it never looked at:
    `run_git(["add", …], cwd=…)`, `_git(repo, ["add", …])`,
    `_git(repo, "add", "-A")`, `run_git([*PREFIX, "add", …])` and
    `argv = ["add", …]; run_git(argv, …)`. A leading argument that is not a
    string literal and not a resolvable list is the repository, not a git word.
    Anything left is `UNREADABLE`, which the caller must not silently drop.
    """
    resolved = _resolve_argv(call, module, function)
    if isinstance(resolved, list) and _forwards_from_the_subcommand_slot(resolved, function):
        return FORWARDED
    return resolved


class _NotAnArgvCandidate:
    """Sentinel: this argument tells `_resolve_argv` nothing about the command words; move on to the next one."""


_SKIP = _NotAnArgvCandidate()


def _resolve_concat_argv(arg: ast.BinOp, module: ast.Module) -> list[ast.expr | _Unreadable]:
    """``left + right`` argv concatenation: a literal-list side expands, anything else is UNREADABLE."""
    parts: list[ast.expr | _Unreadable] = []
    for side in (arg.left, arg.right):
        if isinstance(side, ast.List):
            parts.extend(_expand(list(side.elts), module))
        else:
            parts.append(UNREADABLE)
    return parts


def _resolve_list_or_concat_argv(
    call: ast.Call, module: ast.Module
) -> list[ast.expr | _Unreadable] | None:
    """The first argument that is a list literal or a `left + right` concat of one."""
    for arg in call.args:
        if isinstance(arg, ast.List):
            return _expand(list(arg.elts), module)
        if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add):
            return _resolve_concat_argv(arg, module)
    return None


def _resolve_single_name_argv(
    arg: ast.expr, function: _Function | None, module: ast.Module
) -> list[ast.expr | _Unreadable] | _Forwarded | None | _NotAnArgvCandidate:
    """One non-literal argv argument: a wrapped vararg, an assigned list, a forwarded parameter, or unreadable.

    `_SKIP` means ``arg`` is not a candidate at all (not a `Name`, not the
    vararg-wrapping `Call` shape) and the caller should look at the next one.
    """
    if (
        isinstance(arg, ast.Call)
        and _callee_name(arg.func) in {"list", "tuple", "sorted"}
        and len(arg.args) == 1
        and isinstance(arg.args[0], ast.Name)
        and _is_parameter(arg.args[0].id, function)
    ):
        # `run_git(list(args), cwd=repo, …)` (change_pr.py:69) forwards a
        # vararg through a copy; the words are the caller's.
        return FORWARDED
    if not isinstance(arg, ast.Name):
        return _SKIP
    assigned = _assigned_list(arg.id, function)
    if assigned is not None:
        return _expand(assigned, module)
    if _is_parameter(arg.id, function):
        return FORWARDED
    return [UNREADABLE]


def _resolve_argv(
    call: ast.Call, module: ast.Module, function: _Function | None
) -> list[ast.expr | _Unreadable] | _Forwarded | None:
    """``_argv`` without the forwarded-slot reading, which would recurse."""
    composite = _resolve_list_or_concat_argv(call, module)
    if composite is not None:
        return composite
    # The literal words, before any variable: `_git(worktree, "add", "-A")`
    # hands git two words and a repository, and reading the repository as the
    # argv is how every `_git(repo, "status")` in the package became an
    # offender in an earlier draft of this helper.
    literals = [arg for arg in call.args if _literal(arg) is not None]
    if literals:
        return _expand(literals, module)
    for arg in call.args:
        resolved = _resolve_single_name_argv(arg, function, module)
        if isinstance(resolved, _NotAnArgvCandidate):
            continue
        return resolved
    return None


def _forwards_from_the_subcommand_slot(
    words: list[ast.expr | _Unreadable], function: _Function | None
) -> bool:
    """The subcommand slot holds ``*args`` of the enclosing function.

    `run_git(["-C", str(repo_root), *args], …)` is the commonest wrapper shape
    in the package — six modules spell `_git(cwd, *args)` exactly that way. The
    subcommand is in the CALLER's words, not here, so this call names no
    pathspec of its own and its callers are the sites.
    """
    index = 0
    while index < len(words):
        word = words[index]
        if isinstance(word, _Unreadable):
            return False
        literal = _literal(word)
        if literal in _GLOBAL_FLAGS_TAKING_A_VALUE:
            # `-C` swallows the word after it, which is `str(repo_root)` — a
            # call, not a literal. Reading it as a subcommand candidate is how
            # all six `_git(cwd, *args)` wrappers looked unreadable.
            index += 2
            continue
        if literal is not None and literal.startswith("-") and literal != "--":
            index += 1
            continue
        if literal is not None:
            return False
        name = _starred_name(word)
        return bool(name) and _is_parameter(name, function)
    return False


def _subcommand_index(words: list[ast.expr | _Unreadable]) -> int | None:
    """Where git's subcommand sits in ``words``, by git's own grammar.

    Not position 0: a global-flag prefix comes first in two live call sites, and
    `-c` swallows the word after it, so the subcommand is the first literal that
    is neither a flag nor a flag's value. An unreadable element before it means
    the subcommand cannot be located at all.
    """
    index = 0
    while index < len(words):
        word = words[index]
        if isinstance(word, _Unreadable):
            return None
        literal = _literal(word)
        if literal is None:
            return None
        if literal in _GLOBAL_FLAGS_TAKING_A_VALUE:
            index += 2
            continue
        if literal.startswith("-") and literal != "--":
            index += 1
            continue
        return index
    return None


def _is_flag(node: ast.expr | _Unreadable) -> bool:
    """``node`` is a literal option (`-A`, `--all`), not a pathspec and not the `--` separator."""
    if isinstance(node, _Unreadable):
        return False
    literal = _literal(node)
    return literal is not None and literal.startswith("-") and literal != "--"


def _starred_call_to(node: ast.expr | _Unreadable, name: str) -> bool:
    """``node`` is ``*name(...)`` — a starred call to the named helper."""
    return (
        isinstance(node, ast.Starred)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == name
    )


def _starred_name(node: ast.expr | _Unreadable) -> str:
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


def _callee_name(func: ast.expr) -> str:
    """The bare name this call targets, through a module or `self` qualifier.

    `py_git_subprocess_check.py:102-109` reads both an `ast.Name` and an
    `ast.Attribute` callee for exactly this reason: `git_subprocess.run_git`,
    `self.run_git` and a bare `run_git` are the same function.
    """
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _forwards_a_callers_argv(function: _Function, module: ast.Module, runners: set[str]) -> bool:
    """``function`` hands a known runner an argv it was given, so it is a wrapper.

    The test is `_argv` returning None for that inner call — the census's own
    reading of "the command position holds one of this function's parameters".
    Nothing looser works: accepting a parameter in ANY position marks
    `_git(repo_root, ["add", …])` a wrapper because `repo_root` is a parameter,
    and the fixpoint then swallows most of the package (the first draft of this
    helper returned 1,100 names and read `titled_block(HEADING, body)` as a git
    command). Merely reaching git downstream does not make a function one.
    """
    return any(
        _callee_name(node.func) in runners and isinstance(_argv(node, module, function), _Forwarded)
        for node in _index(module).calls[id(function)]
    )


def _argv_forwarding_wrappers(trees: dict[Path, ast.Module], runners: set[str]) -> set[str]:
    """Names of functions handing a caller's argv straight to one of ``runners``."""
    return {
        node.name
        for tree in trees.values()
        for node in _index(tree).functions
        if _forwards_a_callers_argv(node, tree, runners)
    }


def _imported_names(tree: ast.Module) -> frozenset[str]:
    """Every name ``tree`` pulls in with `from … import …`, under its local alias.

    Read once per tree: every add pass asks it of every module, and the census
    makes that pass once per wrapper level.
    """
    cached = _IMPORTED.get(id(tree))
    if cached is not None and cached[0] is tree:
        return cached[1]
    names = frozenset(
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    )
    _IMPORTED[id(tree)] = (tree, names)
    return names


def _runners_visible_in(tree: ast.Module, package_wrappers: set[str]) -> set[str]:
    """The git runners THIS module can actually call.

    Import-aware on purpose. A package-wide set of bare names cannot tell
    `worktree_environment._run` (a local helper taking a plan) from the `_run`
    that forwards argv in another module, and reads the former as a git command.
    A module reaches a wrapper either by defining one or by importing it, so
    those are the two ways in — which is also how a cross-module `_git` wrapper
    (lg-carry-product-3363) is found, rather than missed by a per-module scan.
    """
    return {"run_git"} | _tree_local_runners(tree) | (package_wrappers & _imported_names(tree))


#: The tree-local half of `_runners_visible_in`, by `id`, with the tree held so
#: the id stays its own — the same identity guard `_INDEX` uses. It does not
#: depend on `package_wrappers`, and the census asks it of all 1,400 modules
#: once per wrapper level, so without this the second level pays for it again.
_LOCAL_RUNNERS: dict[int, tuple[ast.Module, frozenset[str]]] = {}
_IMPORTED: dict[int, tuple[ast.Module, frozenset[str]]] = {}


def _tree_local_runners(tree: ast.Module) -> frozenset[str]:
    """The argv-forwarding wrappers ``tree`` defines itself, read once."""
    cached = _LOCAL_RUNNERS.get(id(tree))
    if cached is not None and cached[0] is tree:
        return cached[1]
    local = frozenset(_argv_forwarding_wrappers({Path("."): tree}, {"run_git"}))
    _LOCAL_RUNNERS[id(tree)] = (tree, local)
    return local


def _git_runner_names(trees: dict[Path, ast.Module]) -> set[str]:
    """Every name, anywhere in the package, that runs a git command line.

    `run_git` plus the thin wrappers forwarding a caller's argv to it — found
    package-wide rather than per-module, because a wrapper is imported by name
    into other modules where a per-module scan would not know it was one
    (lg-carry-product-3363's cross-module `_git`).

    ONE level, deliberately, and not iterated to a fixpoint: these are bare
    function NAMES, and `run`, `_commit` and `_head` are names half the package
    uses for something else, so a second round marks ~900 functions git runners
    and the census starts reading `titled_block(HEADING, body)` as a git
    command. That one level is enough is not assumed — it is asserted by
    `test_no_wrapper_wraps_another_wrapper_unseen`, which fails if a
    second-level wrapper ever appears.
    """
    return {"run_git"} | _argv_forwarding_wrappers(trees, {"run_git"})


#: Nodes CPython interns and shares across every tree (`ast.Load()`, `ast.Not()`
#: and their kind). Their `id` collides between unrelated modules, so an entry
#: for one answers a question about whichever tree wrote it last. The census
#: only ever looks a `Call` up, so they are left out rather than answered wrong.
_SHARED_SINGLETONS = (ast.expr_context, ast.boolop, ast.operator, ast.unaryop, ast.cmpop)


class _TreeIndex(NamedTuple):
    """What one descent of a module answers for every census question below."""

    #: Every function definition in the module, outer before inner.
    functions: list[_Function]
    #: Each node's enclosing function, by `id` — the OUTERMOST one, for a
    #: nested def, which is the answer `_add_sites` has always read.
    enclosing: dict[int, _Function]
    #: Every call in a function's subtree, by that function's `id`, listed
    #: under each function above it as `ast.walk(function)` lists it.
    calls: dict[int, list[ast.Call]]
    #: Every call in the module, module-level ones included, in descent order.
    #: `_add_sites` reads this instead of walking all 1,400 modules again per
    #: pass, and the census makes that pass twice per wrapper level.
    all_calls: list[ast.Call]


#: One index per tree, by `id`, with the tree held so the id stays its own.
#: `source_ast` hands every census the same trees and forbids mutating them, so
#: the index is reusable. The census reads the package up to five times in a
#: single test (a wrapper scan per level, then an add pass per level); without
#: this each of those walks every node of all 1,400 modules again.
_INDEX: dict[int, tuple[ast.Module, _TreeIndex]] = {}


def _index(tree: ast.Module) -> _TreeIndex:
    """``tree`` read once: its functions, their calls, and each node's function.

    One descent carrying the functions in scope, rather than `ast.walk` of
    every function's whole subtree inside another `ast.walk` of the module.
    """
    cached = _INDEX.get(id(tree))
    if cached is not None and cached[0] is tree:
        return cached[1]
    index = _TreeIndex(functions=[], enclosing={}, calls={}, all_calls=[])
    stack: list[tuple[ast.AST, tuple[_Function, ...]]] = [(tree, ())]
    while stack:
        node, chain = stack.pop()
        for child in ast.iter_child_nodes(node):
            inner = chain
            if isinstance(child, _FUNCTION_NODES):
                index.functions.append(child)
                inner = (*chain, child)
                index.calls.setdefault(id(child), [])
            if inner and not isinstance(child, _SHARED_SINGLETONS):
                index.enclosing[id(child)] = inner[0]
            if isinstance(child, ast.Call):
                index.all_calls.append(child)
                for function in chain:
                    index.calls[id(function)].append(child)
            stack.append((child, inner))
    _INDEX[id(tree)] = (tree, index)
    return index


def _enclosing_functions(tree: ast.Module) -> dict[int, _Function]:
    return _index(tree).enclosing


@pytest.fixture(name="package_census", scope="session")
def package_census_fixture(package_trees: dict[Path, ast.Module]) -> dict[Path, ast.Module]:
    """``package_trees`` with every tree indexed, paid once per worker.

    Session setup for the same reason `source_ast` parses there: an index
    filled on first use bills the whole package to whichever census happens to
    run first, inside its call, which the per-test ceiling times. The index
    belongs to no one test, so it is built where no one test pays for it.
    """
    for tree in package_trees.values():
        _index(tree)
    return package_trees


def _add_sites(
    tree: ast.Module, package_wrappers: set[str] | None = None
) -> list[tuple[int, ast.Call, _Function | None]]:
    """Every git call in ``tree`` whose subcommand is `add`, with its enclosing function.

    `worktree add` and `remote add` are not staging adds: their subcommand is
    `worktree` / `remote`, so they never enter this set. A call whose argv this
    census cannot read DOES enter it, and the classifier then refuses to
    account for it — the fail-closed reading, because an argv nobody could read
    may well be an add.
    """
    known = _runners_visible_in(tree, package_wrappers or set())
    enclosing = _enclosing_functions(tree)
    sites = []
    for node in _index(tree).all_calls:
        if _callee_name(node.func) not in known:
            continue
        function = enclosing.get(id(node))
        words = _argv(node, tree, function)
        if words is None or isinstance(words, _Forwarded):
            continue
        index = _subcommand_index(words)
        if index is None:
            # The subcommand could not be located, so this may be an add.
            sites.append((node.lineno, node, function))
            continue
        if _literal(words[index]) == "add":
            sites.append((node.lineno, node, function))
    return sites


def _why_this_add_cannot_name_a_path_git_would_refuse(
    call: ast.Call,
    function: _Function | None,
    module: ast.Module | None = None,
) -> str:
    """How this add is safe, or ``""`` when nothing accounts for it.

    Only three answers are accepted, and `add -A` alone is not one of them: the
    three `add -A` sites in the package do name pathspecs — `excluding_own_files`
    ends the command with `-- :/ :(top,exclude,glob)…`. They are safe because
    `:/` is the whole tree and cannot fail to match, not because they name
    nothing. An argv this census could not read is accounted for by nothing: it
    is a site it did not examine, which is the one answer a guard must never
    give quietly.
    """
    words = _argv(
        call, module if module is not None else ast.Module(body=[], type_ignores=[]), function
    )
    if words is None:
        return ""
    index = _subcommand_index(words)
    if index is None:
        return ""
    words = words[index + 1 :]
    pathspecs = [word for word in words if not _is_flag(word)]
    if any(isinstance(word, _Unreadable) for word in pathspecs):
        return ""
    if not pathspecs:
        return "names no pathspec at all"
    if all(_starred_call_to(word, "excluding_own_files") for word in pathspecs):
        return "whole tree (`:/`) less exclusions, which git cannot fail to match"
    separator_free = [word for word in pathspecs if _literal(word) != "--"]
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
    package_census: dict[Path, ast.Module],
):
    accounted: dict[str, str] = {}
    offenders: list[str] = []
    wrappers = _git_runner_names(package_census)
    for path, tree in package_census.items():
        relative = path.relative_to(PACKAGE).as_posix()
        for line, call, function in _add_sites(tree, wrappers):
            why = _why_this_add_cannot_name_a_path_git_would_refuse(call, function, tree)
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


# ---- AC6's own floor: the census must see an add however it is spelled ------
#
# The census above keys discovery on `_argv(call)[0] == "add"` — a list literal
# whose FIRST element is the string `add`. Two shapes already live in this
# package put the word somewhere that read cannot reach, so an unguarded
# pathspec-naming add written either way is not merely misclassified, it is
# never examined, and the census reports a clean tree. That is the defect AC6
# exists to retire wearing the guard's own hat.

#: An add behind a leading global-flag prefix, as `workspace_github.py:209,252`
#: already spell `[*PUSH_CREDENTIAL_CONFIG, "ls-remote", …]`.
_ADD_BEHIND_A_FLAG_PREFIX = """
def stage(repo_root, paths):
    run_git(["-c", "core.hooksPath=", "add", "-f", "--", *paths], cwd=repo_root, check=True)
"""

#: An add whose argv is assembled into a local first. `chat_publish.py:218` and
#: `worktree_snapshot.py:65` already take argv as a parameter, so the first git
#: word need not be in the calling module at all.
_ADD_VIA_A_VARIABLE = """
def stage(repo_root, paths):
    argv = ["add", "-f", "--", *paths]
    run_git(argv, cwd=repo_root, check=True)
"""


@pytest.mark.parametrize(
    ("shape", "source"),
    [
        ("a leading global-flag prefix", _ADD_BEHIND_A_FLAG_PREFIX),
        ("argv assembled into a local", _ADD_VIA_A_VARIABLE),
    ],
    ids=["flag-prefix", "argv-variable"],
)
def test_the_census_sees_a_pathspec_naming_add_however_it_is_spelled(shape: str, source: str):
    """Each shape names `paths` to `git add` and subtracts nothing, so each is an
    offender. The census must both FIND it and refuse to account for it."""
    tree = ast.parse(source)

    sites = _add_sites(tree)

    assert sites, f"the census never examined the add written as {shape}"
    assert [
        _why_this_add_cannot_name_a_path_git_would_refuse(call, function)
        for _line, call, function in sites
    ] == [""], f"the census accounted for an unguarded add written as {shape}"


def test_a_second_level_of_wrapper_resolution_finds_no_further_add(
    package_census: dict[Path, ast.Module],
):
    """`_git_runner_names` resolves wrappers ONE level, which is a claim.

    It cannot be iterated to a fixpoint over bare names — `run`, `_commit` and
    `_head` are names half the package uses for something else, and a second
    round marks ~900 functions git runners, after which the census reads
    `titled_block(HEADING, body)` as a git command. So the claim that one level
    reaches every add is checked instead of argued: grow the wrapper set by
    another level and assert no add site appears that the first level missed.
    A wrapper wrapping a wrapper, with an add behind it, fails here.
    """
    one_level = _git_runner_names(package_census)
    two_levels = one_level | _argv_forwarding_wrappers(package_census, one_level)

    def sites(wrappers: set[str]) -> set[str]:
        return {
            f"{path.relative_to(PACKAGE).as_posix()}:{line}"
            for path, tree in package_census.items()
            for line, _call, _function in _add_sites(tree, wrappers)
        }

    reached, examined = sites(two_levels), sites(one_level)

    assert reached == examined, (
        "a second level of wrapper resolution reaches an add the census did not examine: "
        f"{sorted(reached - examined)}"
    )


# The four further spellings lg-carry-product-3363 names. The two above are the
# ones this stage was sent back for; these are the rest of the same class, so
# one discovery fix closes both tickets. Each is an unguarded add — the census
# must FIND it and refuse to account for it, exactly as for the two above.
_ADD_THROUGH_A_MODULE_QUALIFIED_RUNNER = """
from loregarden.services.git import git_subprocess

def stage(repo_root, paths):
    git_subprocess.run_git(["add", "-f", "--", *paths], cwd=repo_root, check=True)
"""

_ADD_THROUGH_A_METHOD_RUNNER = """
class Trees:
    def stage(self, repo_root, paths):
        self.run_git(["add", "-f", "--", *paths], cwd=repo_root, check=True)
"""

_ADD_WITH_A_CONCAT_BUILT_ARGV = """
def stage(repo_root, paths):
    run_git(["add", "-f", "--"] + paths, cwd=repo_root, check=True)
"""

_ADD_BEHIND_A_MODULE_CONSTANT_PREFIX = """
PUSH_CREDENTIAL_CONFIG = ("-c", "credential.helper=")

def stage(repo_root, paths):
    run_git([*PUSH_CREDENTIAL_CONFIG, "add", "-f", "--", *paths], cwd=repo_root, check=True)
"""


@pytest.mark.parametrize(
    ("shape", "source"),
    [
        ("a module-qualified runner", _ADD_THROUGH_A_MODULE_QUALIFIED_RUNNER),
        ("a method runner", _ADD_THROUGH_A_METHOD_RUNNER),
        ("a concat-built argv", _ADD_WITH_A_CONCAT_BUILT_ARGV),
        ("a module-constant flag prefix", _ADD_BEHIND_A_MODULE_CONSTANT_PREFIX),
    ],
    ids=["module-qualified", "method-runner", "concat-argv", "constant-prefix"],
)
def test_the_census_sees_an_add_spelled_the_four_further_ways(shape: str, source: str):
    tree = ast.parse(source)

    sites = _add_sites(tree)

    assert sites, f"the census never examined the add written through {shape}"
    assert [
        _why_this_add_cannot_name_a_path_git_would_refuse(call, function, tree)
        for _line, call, function in sites
    ] == [""], f"the census accounted for an unguarded add written through {shape}"


# ---- AC8: the census's cross-module reach ----------------------------------
#
# `_runners_visible_in` reaches a wrapper a module IMPORTS as well as one it
# defines, which is how a cross-module `_git` is found. Nothing exercises that
# arm today: the real-package scan hands it `package_wrappers &
# _imported_names(tree)`, and no module under `server/loregarden/` imports a
# wrapper, so the intersection is always empty and the arm is implemented but
# unproven. An implemented-but-unreached arm of a guard is exactly the
# "reported an answer after examining nothing" defect this whole family exists
# to retire.

#: `change_pr.py:68` defines `_git(repo, *args)` and `:174` already calls
#: `_git(worktree, "add", "-A")` through it. This is the same wrapper, imported
#: into another module and handed pathspecs — the shape that is fatal.
_ADD_THROUGH_A_WRAPPER_IMPORTED_FROM_ANOTHER_MODULE = """
from loregarden.services.change_pr import _git


def stage(repo_root, paths):
    _git(repo_root, "add", "-f", "--", *paths)
"""

#: The one line the census must anchor its report to.
_THE_IMPORTED_WRAPPER_ADD = '    _git(repo_root, "add", "-f", "--", *paths)'

#: The same add, through the same NAME, in a module that imports nothing. A
#: module that neither defines nor imports `_git` cannot call it (that is a
#: NameError), so the wrapper set alone must not make the name a runner —
#: without this the import arm could be replaced by a bare union with
#: `package_wrappers` and every assertion above would still pass.
_ADD_THROUGH_THE_SAME_NAME_WITHOUT_THE_IMPORT = """
def stage(repo_root, paths):
    _git(repo_root, "add", "-f", "--", *paths)
"""


def test_the_census_sees_an_add_through_a_wrapper_imported_from_another_module():
    """The `package_wrappers & _imported_names(tree)` arm, proven rather than assumed.

    Two halves, and the second is what makes the first mean anything. With the
    package wrapper set handed in, the add must be FOUND, reported with the
    `path:line` of the call itself, and accounted for by nothing. With an EMPTY
    wrapper set the same fixture must NOT be reported at all — otherwise the
    test could go green through `{"run_git"} | local` and never touch the import
    arm it claims to prove.
    """
    tree = ast.parse(_ADD_THROUGH_A_WRAPPER_IMPORTED_FROM_ANOTHER_MODULE)
    expected_line = (
        _ADD_THROUGH_A_WRAPPER_IMPORTED_FROM_ANOTHER_MODULE.splitlines().index(
            _THE_IMPORTED_WRAPPER_ADD
        )
        + 1
    )

    sites = _add_sites(tree, {"_git"})

    assert [line for line, _call, _function in sites] == [expected_line], (
        "the census did not report the imported wrapper's add at the line of the call: "
        f"{[line for line, _call, _function in sites]}"
    )
    assert [
        _why_this_add_cannot_name_a_path_git_would_refuse(call, function, tree)
        for _line, call, function in sites
    ] == [""], "the census accounted for an unguarded add through an imported wrapper"
    assert _add_sites(tree, set()) == [], (
        "the fixture is reachable without the package wrapper set, so this test does not "
        "prove the import arm"
    )
    assert _add_sites(ast.parse(_ADD_THROUGH_THE_SAME_NAME_WITHOUT_THE_IMPORT), {"_git"}) == [], (
        "a module that neither defines nor imports `_git` was read as calling it, so the "
        "wrapper set is trusted wholesale rather than intersected with the imports"
    )


def test_the_census_refuses_an_argv_it_cannot_read_rather_than_skipping_it():
    """Fail-closed, which is the reading the rest of the census already takes.

    An argv assembled from something static analysis cannot follow MAY be an
    add, so it is reported with its `path:line` rather than dropped at
    discovery. Dropping it is worse than a false positive: it is a site the
    guard never examined while reporting a clean tree.
    """
    tree = ast.parse("def stage(repo_root):\n    run_git(ARGV_FROM_SOMEWHERE, cwd=repo_root)\n")

    sites = _add_sites(tree)

    assert sites, "an unreadable argv was dropped at discovery instead of reported"
    assert _why_this_add_cannot_name_a_path_git_would_refuse(sites[0][1], sites[0][2], tree) == ""


def test_a_wrapper_forwarding_a_callers_argv_is_not_itself_a_site():
    """The other half of fail-closed: a wrapper names no pathspec of its own.

    `run_git(["-C", str(cwd), *args], …)` is how six modules spell `_git`. Were
    those counted as sites they would each be an offender, the census would be
    permanently red, and the honest answer — their CALLERS are the sites — would
    be lost.
    """
    tree = ast.parse(
        "def _git(cwd, *args):\n"
        "    return run_git(['-C', str(cwd), *args], capture_output=True, text=True)\n"
    )

    assert _add_sites(tree) == []
    assert "_git" in _git_runner_names({Path("wrapper.py"): tree})
