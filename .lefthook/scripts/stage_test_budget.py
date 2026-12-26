#!/usr/bin/env python3
"""Refuse a stage whose tests pass here and fail CI.

An agent-written test that takes 5.5 s passes its own stage, its pre-push (which
runs only the nearest tests, with the per-test ceiling scaled by the load
factor and only reported), and then fails CI on `SlowTestCeilingExceeded`. So
do a test that counts parent directories to find the repo root, or one that
waits on real time: the whole-tree guards that catch them run only in CI. Over
the two weeks to 2026-12-19, at least 37 merge-queue entries failed CI that way.

So when a test-writing or implementing stage finishes, before it can complete,
this gate runs, in the checked tree's own server environment:

1. the whole-tree guard tests (`GUARD_TESTS`), which must pass; then
2. the test files the stage changed, with `--durations=0`, and refuses the stage
   when any of their tests took more than `STAGE_TEST_BUDGET_SECONDS` of
   setup + call. The time is the one the CI ceiling measures
   (`tests/slow_test_ceiling.py` writes it to `$LOREGARDEN_TEST_SECONDS_FILE`):
   the call plus its function-scoped fixtures' setup, with `slow`-marked and
   inherited tests exempt as they are there. The budget is fixed, with no load
   factor, so it is the same verdict on an idle machine and a loaded one.

Whether the changed tests *pass* is not this gate's question: a test-design
stage hands over red tests on purpose. A changed file that does not even
collect is untimed, which is expected before the implementation exists (a
test-writing stage is told so and passes) and a failure after it.

Exit: 0 pass (or a stage this gate does not judge, which it says); 1 refused,
naming each slow test, its time and the rule; 69 (EX_UNAVAILABLE) when it could
not run at all, so the orchestration runner sends it to a person rather than
reporting a pass; the scope resolver's status when the scope cannot be read.

Usage: stage_test_budget.py --repo <root> --scope worktree --from-stage <key> [--base <ref>]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

_LEFTHOOK_SCRIPTS = Path(__file__).resolve().parent
if str(_LEFTHOOK_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_LEFTHOOK_SCRIPTS))

from gate_python_guard import require_supported_python  # noqa: E402 - path set just above

require_supported_python(Path(__file__).name)

from precommit_git_diff import (  # noqa: E402 - path set above
    EXIT_UNEXAMINABLE,
    UnexaminableError,
    repo_relative_posix,
    resolve_gate_scope,
    scrubbed_git_env,
)

#: Seconds of setup + call one changed test may take at a stage's end, with no
#: load factor. See `MEASUREMENT` for why this value.
STAGE_TEST_BUDGET_SECONDS = 2

#: How the budget was chosen, printed with every refusal so it can be checked.
MEASUREMENT = (
    "measured 2026-12-19 on this machine at load average 72-160 on 10 CPUs: 30 tests "
    "sampled from CI's 0.4-5 s call band took a median 0.79x their CI time here (p90 "
    "2.9x, worst 4.7x). None that CI timed under 0.65 s went over 2 s here, and at the "
    "median ratio 2 s here is about 2.5 s in CI, half the ceiling"
)

#: `sysexits.h` EX_UNAVAILABLE, which gate_runner reads as GateOutcome.UNAVAILABLE.
EX_UNAVAILABLE = 69

#: Stage keys whose agent writes tests and hands them over red.
TEST_WRITING_STAGES = frozenset({"test-design", "test-break"})
#: Stage keys whose agent implements against those tests (and may write more).
IMPLEMENTING_STAGES = frozenset(
    {"implement", "backend-impl", "frontend-impl", "work", "experiment"}
)

#: The whole-tree guards CI runs and a stage's nearest tests never reach,
#: relative to `server/`.
GUARD_TESTS = ("tests/test_repo_paths.py", "tests/test_suite_clock_hermeticity.py")

#: The environment variable `tests/slow_test_ceiling.py` writes its record to.
RECORD_ENV = "LOREGARDEN_TEST_SECONDS_FILE"

#: The checkout `tests/repo_paths.find_repo_root` reads before it walks up from
#: the test file. The ambient value names whoever launched the stage — the
#: server exports the PRIMARY checkout (`agents/mcp_context.py`), and a sibling
#: gate sets its own (`mutation_changed_lines.py:driver_env`) — so inheriting it
#: made this gate judge a tree other than its `--repo`: at 166004c48d a worktree
#: stage reported 5 failures and 15 collection errors from the primary
#: checkout's tree, for files that are green in the worktree it was grading.
REPO_ROOT_ENV = "LOREGARDEN_REPO_ROOT"

#: pytest's exit codes for "the tests ran" (some may have failed) and "none collected".
_PYTEST_RAN = (0, 1)
_PYTEST_NONE_COLLECTED = 5

#: A collection error in pytest's short summary: a file path with no `::test`.
_COLLECTION_ERROR_RE = re.compile(r"^ERROR (\S+\.py)(?:\s|$)", re.MULTILINE)

RULE = (
    'Rule ("Tests that survive CI" in your role): keep each test well under 1 s. CI\'s '
    "per-test ceiling is 5 s times the runner's load factor, so a test near it passes here "
    "and fails a loaded runner; this stage budget is fixed, with no load factor. Read the "
    "tree once per module in a module-scoped fixture, skip files that cannot match before "
    "parsing them, and never wait on real time. Only a test that must be slow carries "
    '@pytest.mark.slow(reason="why it cannot be faster").'
)

PytestRunner = Callable[[Sequence[str], Path, dict], "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class Timing:
    """One test's measured seconds, as the ceiling plugin recorded them."""

    nodeid: str
    seconds: float
    exempt: bool


@dataclass
class Verdict:
    """What the changed tests' run decided."""

    over: list[Timing] = field(default_factory=list)
    timed: int = 0
    exempt: list[Timing] = field(default_factory=list)
    uncollected: list[str] = field(default_factory=list)


def read_record(path: Path) -> list[Timing]:
    """The ceiling plugin's record: `{nodeid: {"seconds": s, "exempt": bool}}`.

    A record of any other shape raises (AttributeError, KeyError, TypeError,
    ValueError), which the caller reports as a check that could not run.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    return [
        Timing(nodeid, float(entry["seconds"]), bool(entry["exempt"]))
        for nodeid, entry in data.items()
    ]


def judge(
    timings: Sequence[Timing],
    changed: Sequence[str],
    output: str,
    budget: float = STAGE_TEST_BUDGET_SECONDS,
) -> Verdict:
    """Sort the changed files' tests into over budget, timed and exempt.

    `changed` are paths relative to `server/`, as pytest's node ids spell them.
    A test from a file the stage did not change is not this stage's to judge.
    """
    verdict = Verdict()
    wanted = set(changed)
    for timing in timings:
        if timing.nodeid.split("::", 1)[0] not in wanted:
            continue
        if timing.exempt:
            verdict.exempt.append(timing)
            continue
        verdict.timed += 1
        if timing.seconds > budget:
            verdict.over.append(timing)
    verdict.over.sort(key=lambda timing: -timing.seconds)
    verdict.uncollected = sorted(set(_COLLECTION_ERROR_RE.findall(output)) & wanted)
    return verdict


def find_pytest(server: Path) -> list[str] | None:
    """How to run pytest in the checked tree's own environment, or None."""
    venv_python = server / ".venv" / "bin" / "python"
    if os.access(venv_python, os.X_OK):
        return [str(venv_python), "-m", "pytest"]
    uv = shutil.which("uv")
    if uv:
        return [
            uv,
            "run",
            "--directory",
            str(server),
            "--extra",
            "dev",
            "python",
            "-m",
            "pytest",
        ]
    return None


def _run(argv: Sequence[str], cwd: Path, env: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(argv), cwd=cwd, env=env, capture_output=True, text=True)


def _changed_tests(args: argparse.Namespace, repo: Path) -> list[str]:
    """Changed test files that still exist, relative to `server/`."""

    def select(root: Path | None, candidates: Sequence[Path], discovered: bool) -> list[Path]:
        chosen = []
        for candidate in candidates:
            rel = repo_relative_posix(candidate, root)
            name = rel.rsplit("/", 1)[-1]
            if (
                rel.startswith("server/tests/")
                and name.startswith("test_")
                and name.endswith(".py")
                and candidate.is_file()
            ):
                chosen.append(candidate)
        return chosen

    run = resolve_gate_scope(
        label="stage-test-budget",
        repo=repo,
        diff_scope=args.scope,
        base_ref=args.base,
        explicit_files=[],
        select=select,
    )
    return sorted(repo_relative_posix(path, repo)[len("server/") :] for path in run.files)


def _tail(text: str, lines: int = 60) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:])


def _guards(pytest: Sequence[str], server: Path, env: dict, run: PytestRunner) -> int:
    """Run the whole-tree guards; 0 when they passed."""
    guards = [test for test in GUARD_TESTS if (server / test).is_file()]
    missing = sorted(set(GUARD_TESTS) - set(guards))
    if missing:
        print(f"stage-test-budget: cannot run the guard tests: {', '.join(missing)} missing")
        return EX_UNAVAILABLE
    completed = run([*pytest, "-q", "-p", "no:cacheprovider", *guards], server, env)
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode == 0:
        print(f"stage-test-budget: guard tests passed ({', '.join(guards)})")
        return 0
    print(_tail(output))
    if completed.returncode == 1:
        print(
            "❌ stage-test-budget: a whole-tree guard test failed. Find the repository root "
            "with tests.repo_paths.REPO_ROOT, never Path(__file__).parents[N]; never wait on "
            "real time (use a barrier or an event, or inject a clock)."
        )
        return 1
    print(
        f"stage-test-budget: the guard tests could not run (pytest exited "
        f"{completed.returncode}); nothing was judged"
    )
    return EX_UNAVAILABLE


def _report(verdict: Verdict, from_stage: str, budget: float) -> int:
    for timing in verdict.exempt:
        print(
            f"stage-test-budget: {timing.nodeid} took {timing.seconds:.2f}s; exempt (slow-marked)"
        )
    if verdict.uncollected and from_stage in IMPLEMENTING_STAGES:
        print(
            "❌ stage-test-budget: these changed test files do not collect, so their time "
            f"cannot be judged: {', '.join(verdict.uncollected)}. After implementation they "
            "must at least import."
        )
        return 1
    if verdict.uncollected:
        print(
            f"stage-test-budget: not timed, they do not collect yet: "
            f"{', '.join(verdict.uncollected)} (expected for red tests before the "
            "implementation exists; the implementing stage times them)"
        )
    if verdict.over:
        print(
            f"❌ stage-test-budget: {len(verdict.over)} changed test(s) over the "
            f"{budget:g}s stage budget (setup + call, no load factor):"
        )
        for timing in verdict.over:
            print(f"   {timing.nodeid}: {timing.seconds:.2f}s")
        print(RULE)
        print(f"Why {budget:g}s: {MEASUREMENT}")
        return 1
    print(f"stage-test-budget: {verdict.timed} changed test(s) within the {budget:g}s stage budget")
    return 0


def check(
    args: argparse.Namespace,
    *,
    pytest_cmd: Sequence[str] | None = None,
    run: PytestRunner = _run,
) -> int:
    from_stage = args.from_stage
    if from_stage not in TEST_WRITING_STAGES | IMPLEMENTING_STAGES:
        print(
            f"stage-test-budget: '{from_stage}' is not a test-writing or implementing stage; "
            "not judged"
        )
        return 0
    repo = Path(args.repo).resolve()
    server = repo / "server"
    if not server.is_dir():
        print(f"stage-test-budget: no server/ in {repo}; this gate judges its pytest suite")
        return EX_UNAVAILABLE
    pytest = list(pytest_cmd) if pytest_cmd is not None else find_pytest(server)
    if pytest is None:
        print(f"stage-test-budget: no environment to run pytest in ({server}/.venv, uv)")
        return EX_UNAVAILABLE
    env = scrubbed_git_env()
    env.pop(RECORD_ENV, None)
    # Pinned, never inherited: see REPO_ROOT_ENV.
    env[REPO_ROOT_ENV] = str(repo)

    status = _guards(pytest, server, env, run)
    if status:
        return status
    try:
        changed = _changed_tests(args, repo)
    except UnexaminableError as exc:
        print(f"stage-test-budget: cannot read this stage's changes: {exc}")
        return EXIT_UNEXAMINABLE
    if not changed:
        print("stage-test-budget: this stage changed no server test file; nothing to time")
        return 0

    with tempfile.TemporaryDirectory(prefix="stage-test-budget-") as scratch:
        record = Path(scratch) / "seconds.json"
        completed = run(
            [
                *pytest,
                "-q",
                "-p",
                "no:cacheprovider",
                "--continue-on-collection-errors",
                "--durations=0",
                "--durations-min=0",
                *changed,
            ],
            server,
            {**env, RECORD_ENV: str(record)},
        )
        output = (completed.stdout or "") + (completed.stderr or "")
        print(_tail(output, 120))
        code = completed.returncode
        if code == _PYTEST_NONE_COLLECTED:
            print("stage-test-budget: the changed test files hold no tests; nothing to time")
            return 0
        if code not in _PYTEST_RAN:
            print(f"stage-test-budget: pytest exited {code} on the changed tests; not judged")
            return EX_UNAVAILABLE
        try:
            timings = read_record(record)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print(f"stage-test-budget: pytest wrote no readable timing record ({exc}); not judged")
            return EX_UNAVAILABLE
    return _report(judge(timings, changed, output), from_stage, STAGE_TEST_BUDGET_SECONDS)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--scope", default="worktree")
    parser.add_argument("--base", default="main")
    parser.add_argument("--from-stage", required=True)
    return parser.parse_args(list(argv))


def main(argv: Sequence[str]) -> int:
    return check(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
