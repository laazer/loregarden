"""`workspace-gates.sh` may not report a pass for a gate that printed no verdict.

The dispatcher printed its `[loregarden gates] <checker> — <verdict>` header
only when the gate exited non-zero or wrote something. A gate that selected zero
files printed nothing and exited 0, so it produced no line at all and the run
reported success over code nothing had read. "No findings" and "no input" were
the same output, and that is indistinguishable from "no gate".

What these pin:

* **AC7** every dispatched gate emits exactly one verdict line on every run,
  with the examined count on that same line, read out of the gate's own
  `examined N file(s)` line and consumed rather than re-printed — so the
  operator's output grows by exactly one line per gate and the gate's own
  wording is unchanged when it is run directly.
* **AC8** a gate whose output carries no examined count is `no verdict`, and the
  run exits `EX_UNAVAILABLE` (69), never 0.
* **AC9** `examined 0` is reported, not failed: a `.ts` gate legitimately
  examines zero files on a Python-only diff, and failing that would block every
  server-only branch. The distinction AC8 draws is between a gate that *said*
  zero and a gate that said nothing.
* **AC10** the same shape over the real dispatcher and the real gates, on a
  fixture branch committing `.py`, `.md` **and** `client/src` changes with a
  clean tree. All three kinds, because a client-only branch cannot give every gate a
  non-zero counts — the Python and markdown gates would honestly examine zero.

Stubbed where the dispatcher is what is under test, real where the claim is that
the gates and the dispatcher agree.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import REPO_ROOT
from tests.toolchain import require_commands

_ROOT = REPO_ROOT
_SCRIPTS = _ROOT / ".lefthook" / "scripts"
_DISPATCHER = _SCRIPTS / "workspace-gates.sh"
_EX_UNAVAILABLE = 69

#: `[loregarden gates] <checker> — <verdict>`, the one line per gate an operator
#: reads. ui-design pinned the shape; the count lives inside the verdict.
VERDICT_RE = re.compile(r"^\[loregarden gates\] (?P<checker>\S+) — (?P<verdict>.+)$")

#: The count on the verdict line, e.g. `passed (examined 20 file(s))`.
VERDICT_COUNT_RE = re.compile(r"examined\s+(\d+)\s+file")

#: What a gate prints about its own scope, which the dispatcher consumes.
GATE_EXAMINED_LINE = "gate: examined {n} file(s) — worktree and branch changes since main"

#: A stub gate that says what it examined, or deliberately says nothing.
#: `EXAMINED_<stem>` is the count, or `none` for a gate that prints no count at
#: all — the case AC8 is about.
_PY_STUB = """import os, sys
from pathlib import Path
name = Path(__file__).name
stem = name.split(".")[0]
count = os.environ.get("EXAMINED_" + stem, "3")
if count != "none":
    print("gate: examined " + count + " file(s) — worktree and branch changes since main")
    print("gate: checks passed.")
sys.exit(int(os.environ.get("EXIT_" + stem, "0")))
"""

_TS_STUB = """const path = require("path");
const stem = path.basename(__filename).split(".")[0];
const count = process.env["EXAMINED_" + stem] || "3";
if (count !== "none") {
  console.log(`gate: examined ${count} file(s) — worktree and branch changes since main`);
  console.log("gate: checks passed.");
}
process.exit(Number(process.env["EXIT_" + stem] || "0"));
"""

_RUNNER_STUB = """#!/usr/bin/env bash
exec "{python}" "$@"
"""


def _gates() -> list[str]:
    return subprocess.run(
        ["bash", str(_DISPATCHER), "--list"], capture_output=True, text=True, check=True
    ).stdout.split()


@pytest.fixture
def stubbed(tmp_path: Path) -> Path:
    """A copy of the dispatcher beside stub checkers, so these pin the
    dispatcher's reading of a gate's output rather than any gate's rules."""
    require_commands("node")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(_DISPATCHER, scripts / _DISPATCHER.name)
    (scripts / "server_python.sh").write_text(_RUNNER_STUB.format(python=sys.executable))
    for gate in _gates():
        (scripts / gate).write_text(_PY_STUB if gate.endswith(".py") else _TS_STUB)
    return scripts


def _run(
    scripts: Path,
    *args: str,
    examined: dict[str, str | int] | None = None,
    exits: dict[str, int] | None = None,
) -> subprocess.CompletedProcess:
    env = {**os.environ}
    for gate, count in (examined or {}).items():
        env[f"EXAMINED_{gate.split('.')[0]}"] = str(count)
    for gate, code in (exits or {}).items():
        env[f"EXIT_{gate.split('.')[0]}"] = str(code)
    return subprocess.run(
        ["bash", str(scripts / _DISPATCHER.name), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _verdicts(result: subprocess.CompletedProcess) -> dict[str, str]:
    out = {}
    for line in result.stdout.splitlines():
        match = VERDICT_RE.match(line)
        if match:
            out[match.group("checker")] = match.group("verdict")
    return out


def _verdict_counts(result: subprocess.CompletedProcess) -> dict[str, int | None]:
    counts: dict[str, int | None] = {}
    for checker, verdict in _verdicts(result).items():
        match = VERDICT_COUNT_RE.search(verdict)
        counts[checker] = None if match is None else int(match.group(1))
    return counts


# --------------------------------------------------------------------------- #
# AC7 — one verdict line per gate, always, with the count on it
# --------------------------------------------------------------------------- #


def test_every_gate_emits_a_verdict_line(stubbed: Path) -> None:
    result = _run(stubbed, "--repo", "/w", "--scope", "worktree")

    assert sorted(_verdicts(result)) == sorted(_gates()), result.stdout
    assert result.returncode == 0, result.stdout


def test_the_verdict_line_carries_the_gates_own_examined_count(stubbed: Path) -> None:
    """Each gate reports a different count, so a dispatcher printing one gate's
    count against another's name — or a constant — fails here."""
    counts = {gate: n for n, gate in enumerate(_gates(), start=4)}

    result = _run(stubbed, "--repo", "/w", "--scope", "worktree", examined=counts)

    assert _verdict_counts(result) == counts, result.stdout


def test_a_passing_gate_says_passed_with_its_count(stubbed: Path) -> None:
    result = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined=dict.fromkeys(_gates(), 20)
    )

    for checker, verdict in _verdicts(result).items():
        assert verdict == "passed (examined 20 file(s))", f"{checker}: {verdict}"


def test_the_consumed_examined_line_is_not_printed_twice(stubbed: Path) -> None:
    """AC7: the dispatcher reads the count out of the gate's output and consumes
    that line. Re-printing it would give an operator two counts per gate, which
    is the two-line block ui-design decided against."""
    result = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined=dict.fromkeys(_gates(), 20)
    )

    orphaned = [
        line
        for line in result.stdout.splitlines()
        if line.strip() == GATE_EXAMINED_LINE.format(n=20)
    ]
    assert orphaned == [], result.stdout


def test_the_output_grows_by_exactly_one_line_per_gate(stubbed: Path) -> None:
    """Counted rather than eyeballed: every workspace's pre-commit prints this,
    so "one line per gate" is a number, not a sentiment. Each stub prints an
    examined line (consumed) and one other line (relayed)."""
    gates = _gates()

    result = _run(stubbed, "--repo", "/w", "--scope", "worktree", examined=dict.fromkeys(gates, 20))

    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 2 * len(gates), result.stdout


def test_the_rest_of_a_gates_output_still_reaches_the_operator(stubbed: Path) -> None:
    """Consuming the examined line must not swallow the findings beneath it."""
    (stubbed / "ts_ux_states_check.cjs").write_text(
        'console.log("gate: examined 2 file(s) — worktree and branch changes since main");\n'
        'console.error("client/src/a.tsx:3: <button> has no text");\n'
        "process.exit(1);\n"
    )

    result = _run(stubbed, "--repo", "/w", "--scope", "worktree")

    assert "client/src/a.tsx:3: <button> has no text" in result.stdout
    assert _verdict_counts(result)["ts_ux_states_check.cjs"] == 2, result.stdout


def test_a_real_gate_run_directly_still_prints_its_own_examined_line(
    three_kinds_repo: Path,
) -> None:
    """The dispatcher consumes that line; the gate must still print it.

    Six test modules in this suite match on the `examined N file(s)` wording, so
    moving it into the dispatcher instead of reading it there breaks them — and
    an operator running one gate by hand would lose the count entirely. The real
    gate, not a stub: a stub asserting it prints what the stub prints is not
    evidence about the gates.
    """
    result = subprocess.run(
        [
            "node",
            str(_SCRIPTS / "ts_ux_states_check.cjs"),
            "--repo",
            str(three_kinds_repo),
            "--scope",
            "worktree",
        ],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
        check=False,
    )

    out = result.stdout + result.stderr
    assert re.search(r"examined\s+1\s+file\(s\) — ", out), out
    assert "[loregarden gates]" not in out, "the dispatcher's wording belongs to the dispatcher"


# --------------------------------------------------------------------------- #
# AC8 — a gate that printed no examined count is not a pass
# --------------------------------------------------------------------------- #


def test_a_gate_that_printed_no_count_is_no_verdict(stubbed: Path) -> None:
    result = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined={"ts_ux_states_check.cjs": "none"}
    )

    assert (
        _verdicts(result)["ts_ux_states_check.cjs"] == "no verdict (printed no examined-file count)"
    ), result.stdout


def test_a_run_with_one_silent_gate_never_exits_zero(stubbed: Path) -> None:
    """Every gate exits 0 and one of them said nothing: exactly the run that
    reported success for as long as the shared `scopeArgs` read `worktree` as
    `HEAD`."""
    result = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined={"ts_ux_states_check.cjs": "none"}
    )

    assert result.returncode == _EX_UNAVAILABLE, result.stdout


@pytest.mark.parametrize("gate", _gates())
def test_any_single_silent_gate_unavailables_the_run(stubbed: Path, gate: str) -> None:
    """Parametrized over every gate: a dispatcher that checks the count for the
    gates it was written against and not the rest leaves the same hole in a
    smaller place."""
    result = _run(stubbed, "--repo", "/w", "--scope", "worktree", examined={gate: "none"})

    assert result.returncode == _EX_UNAVAILABLE, result.stdout
    assert "no verdict" in _verdicts(result)[gate], result.stdout


def test_every_other_gate_still_reports_beside_a_silent_one(stubbed: Path) -> None:
    """A silent gate is not a reason to stop: one run must still report
    everything, as it already does for a failing gate."""
    result = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined={"md_report_check.py": "none"}
    )

    assert sorted(_verdicts(result)) == sorted(_gates()), result.stdout


def test_a_real_failure_outranks_a_silent_gate(stubbed: Path) -> None:
    """1 before 69, as the dispatcher already does for an unavailable gate: the
    findings are fixable now, and the silent gate reports itself again next
    run."""
    result = _run(
        stubbed,
        "--repo",
        "/w",
        "--scope",
        "worktree",
        examined={"md_report_check.py": "none"},
        exits={"py_organization_check.py": 1},
    )

    assert result.returncode == 1, result.stdout


def test_a_failing_gate_that_printed_no_count_still_fails(stubbed: Path) -> None:
    """A gate that exits 1 before it can count anything — a crash, an
    unresolvable scope — may not be downgraded to `no verdict` and 69, which
    routes to a human instead of to the agent whose code failed."""
    result = _run(
        stubbed,
        "--repo",
        "/w",
        "--scope",
        "worktree",
        examined={"ts_organization_check.cjs": "none"},
        exits={"ts_organization_check.cjs": 1},
    )

    assert result.returncode == 1, result.stdout


# --------------------------------------------------------------------------- #
# AC9 — examining zero files is reported, not failed
# --------------------------------------------------------------------------- #


def test_a_gate_that_examined_zero_files_says_so_and_passes(stubbed: Path) -> None:
    """A `.ts` gate on a Python-only diff honestly examines zero. Failing that
    would block every server-only branch."""
    result = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined={"ts_ux_states_check.cjs": 0}
    )

    assert _verdict_counts(result)["ts_ux_states_check.cjs"] == 0, result.stdout
    assert result.returncode == 0, result.stdout


def test_every_gate_examining_zero_is_still_a_clean_run(stubbed: Path) -> None:
    """A diff that touches nothing any gate grades — a docs-only `.txt` change —
    is not an outage."""
    result = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined=dict.fromkeys(_gates(), 0)
    )

    assert sorted(_verdicts(result)) == sorted(_gates()), result.stdout
    assert result.returncode == 0, result.stdout


def test_zero_and_silent_are_different_outputs(stubbed: Path) -> None:
    """The learning, as one assertion: "no findings" and "no input" must not be
    the same output. `examined 0` passes; printing nothing does not."""
    zero = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined={"ts_ux_states_check.cjs": 0}
    )
    silent = _run(
        stubbed, "--repo", "/w", "--scope", "worktree", examined={"ts_ux_states_check.cjs": "none"}
    )

    assert zero.returncode == 0
    assert silent.returncode == _EX_UNAVAILABLE
    assert _verdicts(zero)["ts_ux_states_check.cjs"] != _verdicts(silent)["ts_ux_states_check.cjs"]


# --------------------------------------------------------------------------- #
# AC10 — the same shape over the real dispatcher and the real gates
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)


@pytest.fixture
def three_kinds_repo(tmp_path: Path) -> Path:
    """A branch committing `.py`, `.md` AND `client/src` changes, tree clean.

    All three kinds on purpose: a client-only branch cannot give every gate a non-zero
    non-zero count, because the Python and markdown gates would honestly examine zero
    and the test would be asserting the wrong thing (AC9, not AC10).

    Not from a template: it commits twice and the gates read the real
    `client/node_modules`, so it is cheap enough once and shared by nothing.
    """
    require_commands("node", "git")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    for relpath, body in {
        "src/pkg/base.py": "x = 1\n",
        "docs/notes.md": "# Notes\n",
        "client/src/base.ts": "export const x = 1;\n",
    }.items():
        target = repo / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "ticket-branch")
    # Clean work of each kind: the point is the counts, not any gate's rules.
    (repo / "src" / "pkg" / "base.py").write_text("x = 1\ny = 2\n")
    (repo / "docs" / "notes.md").write_text("# Notes\n\nMore.\n")
    (repo / "client" / "src" / "base.ts").write_text("export const x = 1;\nexport const y = 2;\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "agent work")
    assert (
        subprocess.run(
            ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout.strip()
        == ""
    ), "the tree must be clean, or the bug this closes cannot fire"
    return repo


def test_every_real_gate_reports_a_non_zero_count(three_kinds_repo: Path) -> None:
    """The end-to-end claim, and the one a stub cannot make: at the scope the
    orchestration transition gate uses, over a branch whose work is committed,
    no dispatched gate goes silent."""
    result = subprocess.run(
        ["bash", str(_DISPATCHER), "--repo", str(three_kinds_repo), "--scope", "worktree"],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
        check=False,
    )

    counts = _verdict_counts(result)
    assert sorted(counts) == sorted(_gates()), result.stdout + result.stderr
    assert [g for g, n in counts.items() if not n] == [], result.stdout + result.stderr
    assert result.returncode == 0, result.stdout + result.stderr
