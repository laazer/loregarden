#!/usr/bin/env python3
"""Refuse a Python change that adds a copy of code that already exists.

Three loregarden modules each cut, prepared and removed a throwaway worktree in
their own words, and no gate saw it: ruff has no duplicate-code rule, pylint
runs only `too-many-statements`, `client-dup` (jscpd) reads only `client/src`,
and `py-one-home` knows four named mechanisms. A scan of `server/loregarden` at
the client's 10 lines found 14 clones and none of those three; at 6 lines and
50 tokens it found 78, two of the tree copies among them, and the hits read
were real copies.

So this runs jscpd over the repo's Python source root at 6 lines / 50 tokens
and fails on any clone with a side in a line this change touched: new code
that matches code already there, or a copy moved or re-indented. Editing a
line of an existing copy so it differs ends the match, so that is not flagged.
The whole root, because the other side of a copy is usually a file the change
never opened. Diff-scoped, because the copies already in a tree are not this
change's to fix, which is what lets every workspace take the gate on the day it
ships. The root is `python_source_roots`, the one the other Python gates use; a
changed file outside it (a gate script, a hook) is scanned alongside it.

jscpd reads the working tree, so at pre-commit a file staged in part is
judged as it stands on disk.

Not graded: migrations, each a frozen record of one schema change that repeats
its neighbours by design, and tests, whose arrange blocks repeat on purpose.

Waive a clone that must stay two copies with ``# py-clone: allow - <reason>``
on one of its lines in the changed file, or in the comment block directly
above it, with a reason of at least 12 characters a reviewer can check.

jscpd is loregarden's (`client/node_modules/.bin/jscpd`, pinned in
`client/package.json`), found from this script's checkout and not from
``--repo``, so a workspace with no node toolchain of its own is graded too.
Without it, or when it fails, this exits 69 (EX_UNAVAILABLE), which the runner
routes to a person, not a pass.

Usage: py_clone_check.py [--repo R --scope S [--base B]] [files...]
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

_LEFTHOOK_SCRIPTS = Path(__file__).resolve().parent
if str(_LEFTHOOK_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_LEFTHOOK_SCRIPTS))

# Before any sibling import: the gates need 3.11, and on an older interpreter
# they raise at import time and exit 1, indistinguishable from a finding.
from gate_python_guard import require_supported_python  # noqa: E402 - path set just above

require_supported_python(Path(__file__).name)

from gate_entry import (  # noqa: E402 - sys.path is set up just above
    report_findings,
    run_gate,
)
from precommit_git_diff import (  # noqa: E402 - sys.path is set up just above
    GateInvocation,
    UnexaminableError,
    git_common_checkout,
    read_source_text,
    repo_relative_posix,
    scrubbed_git_env,
)
from py_organization_check import (  # noqa: E402 - path set above
    python_files_in_scope,
    python_source_roots,
)

MIN_LINES = 6
MIN_TOKENS = 50
_JSCPD = Path("client") / "node_modules" / ".bin" / "jscpd"
_ALLOW_MARKER = "py-clone: allow"
_MIN_WAIVER_REASON_CHARS = 12
#: jscpd reads ~1,500 files; a run past this is hung, not slow.
_JSCPD_TIMEOUT_SECONDS = 300


class JscpdUnavailable(RuntimeError):
    """jscpd could not be run or gave no report: nothing about clones is known."""


@dataclass(frozen=True)
class Side:
    path: str  # repo-relative posix
    start: int
    end: int

    def __str__(self) -> str:
        return f"{self.path}:{self.start}-{self.end}"


@dataclass(frozen=True)
class Clone:
    lines: int
    first: Side
    second: Side


def _graded(path: Path, repo: Path | None) -> bool:
    """Neither a migration (a frozen record of one schema change) nor a test.

    The one list of what is left out: it filters the changed files and the
    files jscpd is handed alike.
    """
    parts = repo_relative_posix(path, repo).split("/")
    name = parts[-1]
    if {"tests", "migrations", "versions"} & set(parts[:-1]):
        return False
    if name == "conftest.py" or name.startswith(("test_", "migrations")):
        return False
    return not name.endswith("_test.py")


def _graded_files(repo: Path | None, candidates: Sequence[Path], discovered: bool) -> list[Path]:
    return [p for p in python_files_in_scope(repo, candidates, discovered) if _graded(p, repo)]


def jscpd_binary(scripts: Path = _LEFTHOOK_SCRIPTS) -> Path:
    """loregarden's pinned jscpd: this checkout's, else the primary checkout's.

    A linked worktree may have no `client/node_modules` of its own, while the
    primary checkout `--git-common-dir` names does.
    """
    tried = []
    for checkout in (scripts.parent.parent, git_common_checkout(scripts)):
        if checkout is None:
            continue
        binary = checkout / _JSCPD
        if binary.exists():
            return binary
        tried.append(str(binary))
    raise JscpdUnavailable(
        f"no jscpd at {' or '.join(tried)}: run `npm ci` in loregarden's client/"
    )


def scan_files(repo: Path, changed: Sequence[Path]) -> list[Path]:
    """Every graded Python file git knows under the source roots, plus ``changed``.

    Listed by git, not found by jscpd: jscpd's own `.gitignore` reading dropped
    a tracked file `git check-ignore` passes (blobert's `.claude/hooks`), and a
    file it silently drops is a side no copy can be matched against.
    """
    roots = [repo_relative_posix(root, repo) for root in python_source_roots(repo, list(changed))]
    listed = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            *roots,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=scrubbed_git_env(),
    )
    if listed.returncode != 0:
        raise UnexaminableError(f"git ls-files failed: {listed.stderr.strip()}")
    known = {repo / rel for rel in listed.stdout.split("\0") if rel.endswith(".py")}
    files = {p.resolve() for p in known | set(changed) if p.is_file()}
    return sorted(p for p in files if _graded(p, repo))


def _too_short(path: Path, repo: Path) -> bool:
    return len(read_source_text(path, repo=repo).splitlines()) < MIN_LINES


def without_imports(source: str) -> str:
    """``source`` with every import statement blanked, its line numbers kept.

    Two modules importing the same names share no logic to fold, but an import
    list is tokens like any other: it matched this gate's header against a
    sibling gate's, and two operations modules' against each other.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        # Scanned as written, imports and all: a stricter scan, not a skipped
        # one, and py-organization reports the syntax error itself.
        return source
    imports = _ImportLines()
    imports.visit(tree)
    lines = source.splitlines(keepends=True)
    for index in imports.indexes:
        lines[index] = "\n"
    return "".join(lines)


class _ImportLines(ast.NodeVisitor):
    """The 0-based index of every line an import statement spans."""

    def __init__(self) -> None:
        self.indexes: set[int] = set()

    def _mark(self, node: ast.stmt) -> None:
        self.indexes.update(range(node.lineno - 1, node.end_lineno or node.lineno))

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802 - NodeVisitor's naming
        self._mark(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802 - NodeVisitor's naming
        self._mark(node)


def _stage(repo: Path, files: Sequence[Path], into: Path) -> None:
    """Copy ``files`` under ``into`` at their repo-relative paths, imports blanked."""
    for path in files:
        target = into / repo_relative_posix(path, repo)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(without_imports(read_source_text(path, repo=repo)), encoding="utf-8")


def scan(repo: Path, files: Sequence[Path]) -> list[Clone]:
    """Every clone jscpd finds among ``files``, at this gate's thresholds.

    jscpd reads staged copies with imports blanked (`without_imports`), through
    a config of ours, so a repo's own `.jscpd.json` (blobert's sets 10 lines)
    changes nothing. Line numbers are the originals', so a report names the
    real file's lines.
    """
    binary = jscpd_binary()
    work = Path(tempfile.mkdtemp(prefix="py-clone-")).resolve()
    staged = work / "src"
    try:
        _stage(repo, files, staged)
        config = {
            "path": [str(staged)],
            "format": ["python"],
            "minLines": MIN_LINES,
            "minTokens": MIN_TOKENS,
            # weak: comments are not tokens, so a comment put inside a copy (a
            # waiver marker among them) does not end the match and hide it.
            "mode": "weak",
            "gitignore": False,
            "reporters": ["json"],
            "output": str(work / "out"),
            "silent": True,
        }
        (work / "jscpd.json").write_text(json.dumps(config), encoding="utf-8")
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv, loregarden's own pinned binary
                [str(binary), "--config", str(work / "jscpd.json"), "--silent"],
                cwd=staged,
                capture_output=True,
                text=True,
                timeout=_JSCPD_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise JscpdUnavailable(f"jscpd did not run: {exc}") from exc
        report = work / "out" / "jscpd-report.json"
        if (
            done.returncode == 0
            and not report.is_file()
            and all(_too_short(p, repo) for p in files)
        ):
            # jscpd skips a file under minLines and, with none left, exits 0
            # writing nothing. Files that short cannot hold a clone, which is
            # checked here rather than taken from the silence.
            return []
        if done.returncode != 0 or not report.is_file():
            tail = (done.stderr or done.stdout or "").strip()[-600:]
            raise JscpdUnavailable(f"jscpd exited {done.returncode} with no report: {tail}")
        return parse_report(json.loads(report.read_text(encoding="utf-8")), staged)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _side(entry: dict, root: Path | None) -> Side:
    name = Path(entry["name"])
    if root is not None:
        # jscpd names a file relative to its cwd, the staged root, or absolutely.
        name = (name if name.is_absolute() else root / name).resolve().relative_to(root)
    return Side(name.as_posix(), int(entry["start"]), int(entry["end"]))


def parse_report(report: dict, root: Path | None = None) -> list[Clone]:
    """Clones as jscpd reports them, each side named relative to ``root``."""
    return [
        Clone(int(d["lines"]), _side(d["firstFile"], root), _side(d["secondFile"], root))
        for d in report.get("duplicates", [])
    ]


def _waiver(lines: list[str], start: int, end: int) -> str | None:
    """The reason written on the clone's lines or the comment block above, if any."""
    first = start
    while first > 1 and lines[first - 2].strip().startswith("#"):
        first -= 1
    for line in lines[first - 1 : min(end, len(lines))]:
        if _ALLOW_MARKER in line:
            return line.split(_ALLOW_MARKER, 1)[1].lstrip(" -:\t").strip()
    return None


def findings(clones: Sequence[Clone], touched: dict[str, set[int] | None], read) -> list[str]:
    """One message per clone with a side in a touched line and no sufficient waiver.

    ``touched`` maps each graded file's relpath to the lines this change
    touched (``None``: the whole file). ``read(relpath)`` returns its text.
    """
    found: list[str] = []
    for clone in clones:
        for side, other in ((clone.first, clone.second), (clone.second, clone.first)):
            if side.path not in touched:
                continue
            lines_touched = touched[side.path]
            span = set(range(side.start, side.end + 1))
            if lines_touched is not None and not lines_touched & span:
                continue
            reason = _waiver(read(side.path).splitlines(), side.start, side.end)
            if reason is not None and len(reason) >= _MIN_WAIVER_REASON_CHARS:
                break
            if reason is not None:
                found.append(
                    f"   {side}: waived with no real reason; say why the copies must "
                    f"differ, in at least {_MIN_WAIVER_REASON_CHARS} characters"
                )
            else:
                found.append(f"   {side}: {clone.lines} lines also at {other}")
            break  # one message per clone, from the first changed side
    return found


def main(argv: list[str]) -> int:
    return run_gate(argv, _check, unavailable=(JscpdUnavailable,))


def _check(invocation: GateInvocation) -> int:
    run = invocation.scope(_graded_files)
    if not run.files:
        return 0
    if run.repo is None:
        raise JscpdUnavailable("not inside a git checkout, so there is no source root to scan")
    repo = run.repo
    touched = {repo_relative_posix(p, repo): run.touched_lines(p) for p in run.files}
    clones = scan(repo, scan_files(repo, run.files))
    failures = findings(clones, touched, lambda rel: read_source_text(repo / rel, repo=repo))
    return report_findings(
        invocation.label,
        failures,
        passed="clone check passed.",
        headline="This change adds code that already exists elsewhere:",
        why="Move the shared lines into one function both places call, or waive\n"
        f"   with `# {_ALLOW_MARKER} - <why they must differ>`.",
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
