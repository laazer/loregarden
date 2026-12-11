#!/usr/bin/env python3
"""Keep git subprocess calls routed through the shared env-scrubbing helper.

GIT_DIR overrides `cwd`. A `subprocess.run(["git", ...], cwd=repo)` that passes
the ambient environment through therefore operates on whatever repository the
parent was bound to — not `repo`. That is not hypothetical: it was the root
cause of the pre-push worktree failures, and seven services carried the defect.

`loregarden.services.git.git_subprocess.run_git` scrubs the repo-binding variables
and is the one place allowed to build a raw git argv. This gate keeps it that
way, because the invariant is otherwise invisible — the broken call looks
exactly like the correct one at the call site.

`gh` is covered too: it resolves the repo by shelling out to git, so it inherits
the same binding.

Escape hatch: a call that passes an explicit `env=` is deliberate about the
child environment and is left alone. That is how `gh` calls pass
(`env=scrubbed_git_env()`), and it keeps the gate from blocking a genuinely
custom environment.

Usage: py_git_subprocess_check.py [staged files...]
"""

import ast
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Optional

_LEFTHOOK_SCRIPTS = Path(__file__).resolve().parent
if str(_LEFTHOOK_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_LEFTHOOK_SCRIPTS))

# Before any sibling import, and before this module's own annotations are
# evaluated: the gates need 3.11, and on an older interpreter they raise at
# import time and exit 1 — indistinguishable from a finding. Refuse with
# EX_UNAVAILABLE instead, so the runner reports "could not run" (657).
from gate_python_guard import require_supported_python  # noqa: E402 - path set just above

require_supported_python(Path(__file__).name)

from precommit_git_diff import (  # noqa: E402 - sys.path is set up just above
    GateInvocation,
    UnexaminableError,
    UnexaminableFileError,
    parse_gate_argv,
    parse_python_source,
    read_source_text,
    resolve_gate_scope,
)
from py_organization_check import python_files_in_scope  # noqa: E402 - path set above

# Commands that resolve a repository through git's environment.
_GUARDED_COMMANDS: frozenset[str] = frozenset({"git", "gh"})

# subprocess entry points that spawn a child process.
_SPAWN_FUNCTIONS: frozenset[str] = frozenset(
    {
        "run",
        "Popen",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
    }
)

# The helper itself must build a raw git argv — it is the chokepoint.
_HELPER_SUFFIX = ("loregarden", "services", "git", "git_subprocess.py")

_HELP = """
💡 Fix: route it through the shared helper.

    from loregarden.services.git.git_subprocess import run_git

    run_git(["status", "--porcelain"], cwd=repo, capture_output=True, text=True)

`run_git` is a thin subprocess.run passthrough — check/text/capture_output/timeout
all still mean what they mean — but it strips GIT_DIR, GIT_WORK_TREE and the other
repo-binding variables from the child, so `cwd` actually decides the repository.

Passing an explicit `env=` also satisfies this gate, for calls that are
deliberate about the child environment (e.g. `env=scrubbed_git_env()`).
"""


def _is_exempt(path: Path) -> bool:
    """The helper defines the chokepoint; tests legitimately drive git directly.

    Tests build throwaway repos in tmp_path and assert on real git behaviour —
    including a guard test that requires an *unscrubbed* call to prove GIT_DIR
    really does hijack one. conftest scrubs the ambient env for the suite.
    """
    parts = path.parts
    if "tests" in parts or path.name.startswith("test_"):
        return True
    return parts[-len(_HELPER_SUFFIX) :] == _HELPER_SUFFIX


def _spawn_call_name(func: ast.expr) -> str | None:
    """Return the subprocess entry point this call targets, if any."""
    # subprocess.run(...) / sp.run(...)
    if isinstance(func, ast.Attribute) and func.attr in _SPAWN_FUNCTIONS:
        return func.attr
    # run(...) after `from subprocess import run`
    if isinstance(func, ast.Name) and func.id in _SPAWN_FUNCTIONS:
        return func.id
    return None


def _guarded_command(node: ast.Call) -> str | None:
    """The guarded command this call spawns, if it is statically knowable.

    Handles the list form (`["git", "status"]`) and the shell-string form
    (`"git status"`). A command built from a variable is not statically
    knowable; those are skipped rather than guessed at, to keep the gate free
    of false positives.
    """
    if not node.args:
        return None

    first = node.args[0]

    if isinstance(first, ast.List) and first.elts:
        head = first.elts[0]
        if isinstance(head, ast.Constant) and isinstance(head.value, str):
            name = Path(head.value).name
            return name if name in _GUARDED_COMMANDS else None
        return None

    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        tokens = first.value.split()
        if tokens:
            name = Path(tokens[0]).name
            return name if name in _GUARDED_COMMANDS else None

    return None


def _has_explicit_env(node: ast.Call) -> bool:
    """True when the call decides the child environment itself."""
    return any(kw.arg == "env" for kw in node.keywords)


def violations_in(path: Path, *, repo: Optional[Path]) -> list[tuple[int, str, str]]:
    source = read_source_text(path, repo=repo)
    try:
        tree = parse_python_source(source, path)
    except SyntaxError as exc:
        # A file this gate could not parse is not a file it cleared.
        raise UnexaminableFileError(
            f"{path}:{exc.lineno}: this run could not parse it, so it cannot be "
            f"reported clean ({exc.msg})"
        ) from exc

    found: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        spawn = _spawn_call_name(node.func)
        if spawn is None:
            continue
        command = _guarded_command(node)
        if command is None or _has_explicit_env(node):
            continue
        found.append((node.lineno, command, spawn))
    return found


def main(argv: list[str]) -> int:
    invocation = parse_gate_argv(argv)
    try:
        return _check(invocation)
    except UnexaminableError as exc:
        # One handler for the one invariant: a scope this run could not resolve,
        # and a file it could not read, are both things it did not examine.
        print(f"{invocation.label}: cannot determine what to examine: {exc}")
        return 1


def _graded_files(repo: Optional[Path], candidates: Sequence[Path], discovered: bool) -> list[Path]:
    """The Python files in scope this gate has an opinion about."""
    in_scope = python_files_in_scope(repo, candidates, discovered)
    return [path for path in in_scope if not _is_exempt(path)]


def _check(invocation: GateInvocation) -> int:
    # Through `resolve_gate_scope` like the other three, which is what prints
    # the `examined N file(s)` line. Before this the gate read argv as a bare
    # path list: `--repo`/`--scope` and their values failed the `.py` test, so
    # an orchestration-style invocation graded zero files and exited 0 in
    # silence — indistinguishable from a gate that read everything and found
    # nothing, which is the shape 546 removed everywhere else (595).
    run = resolve_gate_scope(
        label=invocation.label,
        repo=invocation.repo,
        diff_scope=invocation.diff_scope,
        base_ref=invocation.base_ref,
        explicit_files=invocation.files,
        select=_graded_files,
    )

    if not run.files:
        # The count above already said zero. Adding "check passed" to it would
        # be a success claim about nothing examined, which is the thing the
        # count exists to make visible — so the three sibling gates stop here
        # too, and so does this one.
        return 0

    failures: list[str] = []
    # Deliberately *not* diff-scoped, unlike its siblings. This gate has always
    # graded a listed file whole, and narrowing it to touched lines here would
    # quietly stop flagging an unscrubbed call that a change merely moved past.
    # Adopting the scope resolver is about knowing what to read and saying how
    # much was read; it is not licence to read less.
    for path in run.files:
        for lineno, command, spawn in violations_in(path, repo=run.repo):
            failures.append(f"   {path}:{lineno}: subprocess.{spawn}([{command!r}, ...]) — no env=")

    if not failures:
        print(f"{invocation.label}: git subprocess check passed.")
        return 0

    print("❌ Unscrubbed git subprocess call (inherits GIT_DIR):")
    print("   GIT_DIR overrides cwd, so this can operate on the wrong repository.")
    print()
    for failure in failures:
        print(failure)
    print(_HELP)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
