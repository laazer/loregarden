#!/usr/bin/env python3
"""Keep each shared server mechanism in the one module that owns it.

Four mechanisms were each re-typed module by module until the copies drifted.
"In flight" meant ``QUEUED`` + live in one module and live only in the next. Eight
timers carried their own loop. Thirteen schedulers each read the inline switch
and built their own thread. Four chat paths each failed a run row by hand. Each
now has one home, and this gate keeps a new copy from appearing beside it,
because a copy looks exactly like correct code at the place it is written.

What it flags, on changed lines only (diff-scoped like its siblings):

- **status-group** — a literal tuple/set/list (or ``frozenset(...)`` of one) whose
  members are exactly one of the named groups in
  ``loregarden.models.domain.status_groups``. Import the group instead.
- **periodic-loop** — an ``async def`` with a loop that awaits both
  ``asyncio.sleep`` and ``asyncio.to_thread``: a background timer. Use
  ``loregarden.core.periodic.run_every``.
- **inline-switch** — the literal name of an inline switch
  (``LOREGARDEN_SYNC_RUNS`` / ``LOREGARDEN_SYNC_ORCHESTRATION``). Use
  ``loregarden.core.background`` (``start_in_background`` / ``runs_inline``).
- **fail-in-place** — a function that both marks a run's usage interrupted
  (``ensure_terminal_usage_status(..., interrupted=True)``) and sets it FAILED
  (``set_run_status(..., RunStatus.FAILED, ...)``): failing a run outside
  ``complete_run`` by hand. Use ``loregarden.services.runs.run_failure.fail_run_in_place``.

Each rule's own home is exempt, and so are tests, which keep their own literal
oracles and set the switches. Waive a finding with
``# py-org: allow-own-copy - <reason>`` on its lines or in the comment block just
above, for a copy that genuinely differs (a set that only looks like a group,
a loop that is not a timer). The reason is a claim a reviewer checks.

Usage: py_one_home_check.py [--repo R --scope S [--base B]] [files...]
"""

import ast
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

_LEFTHOOK_SCRIPTS = Path(__file__).resolve().parent
if str(_LEFTHOOK_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_LEFTHOOK_SCRIPTS))

# Before any sibling import: the gates need 3.11, and on an older interpreter
# they raise at import time and exit 1, indistinguishable from a finding.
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

_ALLOW_MARKER = "# py-org: allow-own-copy"

#: A marker with nothing after it is a reflex, not a decision.
_MIN_WAIVER_REASON_CHARS = 12

#: The named groups, by enum and members. Kept equal to
#: `loregarden.models.domain.status_groups` by `test_one_home_gate`, which
#: imports both; this script cannot import the server package (it runs under
#: whatever python3 the hook finds).
STATUS_GROUPS: dict[tuple[str, frozenset[str]], str] = {
    (
        "RunStatus",
        frozenset({"SUCCEEDED", "FAILED", "CANCELLED"}),
    ): "TERMINAL_RUN_STATUSES",
    (
        "RunStatus",
        frozenset({"RUNNING", "AWAITING_PERMISSION"}),
    ): "IN_PROGRESS_RUN_STATUSES",
    (
        "RunStatus",
        frozenset({"QUEUED", "RUNNING", "AWAITING_PERMISSION"}),
    ): "UNFINISHED_RUN_STATUSES",
    ("TicketState", frozenset({"DONE", "WONT_DO"})): "CLOSED_TICKET_STATES",
    ("TicketState", frozenset({"DONE", "WONT_DO", "PARKED"})): "SETTLED_TICKET_STATES",
}

#: The environment variables `core.background.InlineSwitch` names.
# py-org: allow-own-copy - this gate's own vocabulary of the switches it flags
INLINE_SWITCHES = frozenset({"LOREGARDEN_SYNC_RUNS", "LOREGARDEN_SYNC_ORCHESTRATION"})

# `ast` node types are a closed, foreign hierarchy, and `match` would be a
# SyntaxError on the old interpreter the guard above exists to refuse; every
# isinstance below is that case.


def _dotted(node: ast.expr) -> str:
    """``a.b.c`` for a Name/Attribute chain, else ``""``."""
    if isinstance(node, ast.Name):  # py-org: allow-isinstance
        return node.id
    if isinstance(node, ast.Attribute):  # py-org: allow-isinstance
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else ""
    return ""


def _group_named(node: ast.AST) -> str | None:
    """The status group a literal collection spells, if it spells exactly one."""
    if (
        isinstance(node, ast.Call)  # py-org: allow-isinstance
        and _dotted(node.func) in {"frozenset", "set", "tuple"}  # py-org: allow-string
        and len(node.args) == 1
        and not node.keywords
    ):
        node = node.args[0]
    collection = (ast.Tuple, ast.Set, ast.List)
    if not isinstance(node, collection):  # py-org: allow-isinstance
        return None
    if not node.elts:
        return None
    enums: set[str] = set()
    members: set[str] = set()
    for element in node.elts:
        if not isinstance(element, ast.Attribute):  # py-org: allow-isinstance
            return None
        enum = _dotted(element.value)
        if not enum:
            return None
        enums.add(enum.rsplit(".", 1)[-1])
        members.add(element.attr)
    if len(enums) != 1 or len(members) != len(node.elts):
        return None
    return STATUS_GROUPS.get((enums.pop(), frozenset(members)))


def _status_group(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str | None:
    group = _group_named(node)
    if group is None:
        return None
    # The inner literal of `frozenset({...})` is the same finding as its call.
    parent = parents.get(node)
    if parent is not None and _group_named(parent) == group:
        return None
    return f"restates {group}; import it from loregarden.models.domain.status_groups"


def _awaited_calls(loop: ast.AST) -> set[str]:
    names: set[str] = set()
    for inner in ast.walk(loop):
        if not isinstance(inner, ast.Await):  # py-org: allow-isinstance
            continue
        if isinstance(inner.value, ast.Call):  # py-org: allow-isinstance
            names.add(_dotted(inner.value.func))
    return names


def _periodic_loop(node: ast.AST, _parents: dict[ast.AST, ast.AST]) -> str | None:
    if not isinstance(node, ast.AsyncFunctionDef):  # py-org: allow-isinstance
        return None
    for loop in ast.walk(node):
        if isinstance(loop, (ast.While, ast.For)):  # py-org: allow-isinstance
            awaited = _awaited_calls(loop)
            if {"asyncio.sleep", "asyncio.to_thread"} <= awaited:
                return (
                    f"`{node.name}` is a background timer loop; "
                    "use loregarden.core.periodic.run_every"
                )
    return None


def _inline_switch(node: ast.AST, _parents: dict[ast.AST, ast.AST]) -> str | None:
    if (
        isinstance(node, ast.Constant)  # py-org: allow-isinstance
        and isinstance(node.value, str)  # py-org: allow-isinstance
        and node.value in INLINE_SWITCHES
    ):
        return (
            f"reads {node.value} by name; use loregarden.core.background "
            "(start_in_background, or runs_inline(InlineSwitch...))"
        )
    return None


def _calls_in(function: ast.AST) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for n in ast.walk(function):
        if isinstance(n, ast.Call):  # py-org: allow-isinstance
            calls.append(n)
    return calls


def _marks_interrupted(call: ast.Call) -> bool:
    return _dotted(call.func).endswith("ensure_terminal_usage_status") and any(
        kw.arg == "interrupted"
        and isinstance(kw.value, ast.Constant)  # py-org: allow-isinstance
        and kw.value.value is True
        for kw in call.keywords
    )


def _sets_failed(call: ast.Call) -> bool:
    return _dotted(call.func).endswith("set_run_status") and any(
        _dotted(arg) == "RunStatus.FAILED" for arg in call.args
    )


def _fail_in_place(node: ast.AST, _parents: dict[ast.AST, ast.AST]) -> str | None:
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    if not isinstance(node, functions):  # py-org: allow-isinstance
        return None
    calls = _calls_in(node)
    if any(_marks_interrupted(c) for c in calls) and any(_sets_failed(c) for c in calls):
        return (
            f"`{node.name}` fails a run row by hand; "
            "use loregarden.services.runs.run_failure.fail_run_in_place"
        )
    return None


@dataclass(frozen=True)
class Rule:
    name: str
    #: The module that owns the mechanism, as path parts from the package root.
    home: tuple[str, ...]
    detect: Callable[[ast.AST, dict[ast.AST, ast.AST]], str | None]
    #: Text a match cannot occur without. A file containing none of it is not
    #: walked for this rule: the scan is ~1,300 files, and most hold none.
    needles: tuple[str, ...]


RULES = (
    Rule(
        "status-group",
        ("loregarden", "models", "domain", "status_groups.py"),
        _status_group,
        tuple(sorted({enum for enum, _ in STATUS_GROUPS})),
    ),
    Rule("periodic-loop", ("loregarden", "core", "periodic.py"), _periodic_loop, ("to_thread",)),
    Rule(
        "inline-switch",
        ("loregarden", "core", "background.py"),
        _inline_switch,
        tuple(sorted(INLINE_SWITCHES)),
    ),
    Rule(
        "fail-in-place",
        ("loregarden", "services", "runs", "run_failure.py"),
        _fail_in_place,
        ("ensure_terminal_usage_status",),
    ),
)


def _is_test(path: Path) -> bool:
    return "tests" in path.parts or path.name.startswith("test_") or path.name == "conftest.py"


def _waiver_reason(line: str) -> str | None:
    if _ALLOW_MARKER not in line:
        return None
    return line.split(_ALLOW_MARKER, 1)[1].lstrip(" -:\t").strip()


def _waiver(lines: list[str], lineno: int, end_lineno: int) -> str | None:
    """The reason written on the finding's lines or the comment block above, if any."""
    first = lineno
    while first > 1 and lines[first - 2].strip().startswith("#"):
        first -= 1
    for i in range(first, min(end_lineno, len(lines)) + 1):
        reason = _waiver_reason(lines[i - 1])
        if reason is not None:
            return reason
    return None


def violations_in(path: Path, *, repo: Path | None) -> list[tuple[int, int, str]]:
    """``(lineno, end_lineno, message)`` for each copy of an owned mechanism in ``path``."""
    source = read_source_text(path, repo=repo)
    try:
        # Every file is parsed, even one no rule could match: a file this gate
        # could not parse is not a file it cleared.
        tree = parse_python_source(source, path)
    except SyntaxError as exc:
        raise UnexaminableFileError(
            f"{path}:{exc.lineno}: this run could not parse it, so it cannot be "
            f"reported clean ({exc.msg})"
        ) from exc
    rules = [
        rule
        for rule in RULES
        if path.parts[-len(rule.home) :] != rule.home
        and any(needle in source for needle in rule.needles)
    ]
    if not rules:
        return []
    lines = source.splitlines()
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    found: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        # Every shape a rule matches is a statement or an expression, which carry lines.
        if not isinstance(node, (ast.stmt, ast.expr)):  # py-org: allow-isinstance
            continue
        for rule in rules:
            message = rule.detect(node, parents)
            if message is None:
                continue
            lineno = node.lineno
            end = node.end_lineno or lineno
            reason = _waiver(lines, lineno, end)
            if reason is not None and len(reason) >= _MIN_WAIVER_REASON_CHARS:
                continue
            if reason is not None:
                message = (
                    f"{rule.name}: waived with no real reason; say why this copy differs, "
                    f"in at least {_MIN_WAIVER_REASON_CHARS} characters"
                )
            else:
                message = f"{rule.name}: {message}"
            found.append((lineno, end, message))
    return sorted(found)


def _graded_files(repo: Path | None, candidates: Sequence[Path], discovered: bool) -> list[Path]:
    in_scope = python_files_in_scope(repo, candidates, discovered)
    return [path for path in in_scope if not _is_test(path)]


def main(argv: list[str]) -> int:
    invocation = parse_gate_argv(argv)
    try:
        return _check(invocation)
    except UnexaminableError as exc:
        print(f"{invocation.label}: cannot determine what to examine: {exc}")
        return 1


def _check(invocation: GateInvocation) -> int:
    run = resolve_gate_scope(
        label=invocation.label,
        repo=invocation.repo,
        diff_scope=invocation.diff_scope,
        base_ref=invocation.base_ref,
        explicit_files=invocation.files,
        select=_graded_files,
    )
    if not run.files:
        return 0

    failures: list[str] = []
    for path in run.files:
        touched = run.touched_lines(path)
        for lineno, end, message in violations_in(path, repo=run.repo):
            # A finding is this change's when any of its lines is.
            if touched is not None and not touched & set(range(lineno, end + 1)):
                continue
            failures.append(f"   {path}:{lineno}: {message}")

    if not failures:
        print(f"{invocation.label}: one-home check passed.")
        return 0

    print(f"{invocation.label}: ❌ A shared mechanism copied outside its home:")
    print("   Copies drift: each one is a place the next fix to the original will not reach.")
    print()
    for failure in failures:
        print(failure)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
