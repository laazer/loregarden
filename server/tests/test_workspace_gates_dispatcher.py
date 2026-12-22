"""`workspace-gates.sh`: the one list of gates other workspaces run.

Its contract is what the managed pre-commit block and every orchestration
profile depend on: each gate sees only its own language's files, every gate runs
even after one fails, and the exit code keeps "could not run" (69) apart from
"failed" (1) so the orchestration runner routes each to the right handler.

The checkers are replaced with stubs that log their argv and exit with a code
read from the environment, so these pin the dispatcher, not the rules. Each stub
also prints an `examined N file(s)` line, because a gate that prints none is no
longer a pass — `test_gate_verdict_lines.py` is where that rule lives.
"""

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import REPO_ROOT
from tests.toolchain import require_commands

_ROOT = REPO_ROOT
_DISPATCHER = _ROOT / ".lefthook" / "scripts" / "workspace-gates.sh"
_EX_UNAVAILABLE = 69

_PY_STUB = """import os, sys
from pathlib import Path
name = Path(__file__).name
with open(os.environ["GATE_LOG"], "a") as log:
    log.write(name + " " + " ".join(sys.argv[1:]) + "\\n")
print("gate: examined 3 file(s) — worktree and branch changes since main")
sys.exit(int(os.environ.get("EXIT_" + name.split(".")[0], "0")))
"""

_TS_STUB = """const fs = require("fs");
const path = require("path");
const name = path.basename(__filename);
fs.appendFileSync(process.env.GATE_LOG, name + " " + process.argv.slice(2).join(" ") + "\\n");
console.log("gate: examined 3 file(s) — worktree and branch changes since main");
process.exit(Number(process.env["EXIT_" + name.split(".")[0]] || "0"));
"""

#: Stands in for server_python.sh and records that it was the route taken.
_RUNNER_STUB = """#!/usr/bin/env bash
echo "via-server-python $(basename "$1")" >> "$GATE_LOG"
exec "{python}" "$@"
"""


def _gates() -> list[str]:
    return subprocess.run(
        ["bash", str(_DISPATCHER), "--list"], capture_output=True, text=True, check=True
    ).stdout.split()


@pytest.fixture
def stubbed(tmp_path: Path) -> Path:
    """A copy of the dispatcher beside stub checkers, so it runs nothing real."""
    require_commands("node")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(_DISPATCHER, scripts / _DISPATCHER.name)
    (scripts / "server_python.sh").write_text(_RUNNER_STUB.format(python=sys.executable))
    for gate in _gates():
        (scripts / gate).write_text(_PY_STUB if gate.endswith(".py") else _TS_STUB)
    return scripts


def _run(scripts: Path, *args: str, exits: dict[str, int] | None = None):
    log = scripts.parent / "gate.log"
    log.unlink(missing_ok=True)
    env = {**os.environ, "GATE_LOG": str(log)}
    for gate, code in (exits or {}).items():
        env[f"EXIT_{gate.split('.')[0]}"] = str(code)
    result = subprocess.run(
        ["bash", str(scripts / _DISPATCHER.name), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


#: The gates, in the order `GATES=(…)` registers them. The duplicate-block gate
#: is appended LAST: lg-carry-product-3360 registers it with one line, and the
#: position is the one choice that line makes — pinned here so a reviewer reads
#: it as a choice rather than discovering it from a failure.
EXPECTED_GATES = [
    "py_organization_check.py",
    "py_silent_except_check.py",
    "py_ceiling_marker_check.py",
    "py_clone_check.py",
    "md_report_check.py",
    "ts_organization_check.cjs",
    "ts_no_silent_failures_check.cjs",
    "ts_ux_states_check.cjs",
    "ts_duplicate_block_check.py",
]


def test_lists_the_nine_workspace_gates():
    """AC9. Every workspace gets the new gate from this one list, with no
    reinstall: the managed block names no gate and delegates here. Its half of
    that criterion is `test_lefthook_portability.py`'s installed-block test,
    which must keep passing UNCHANGED."""
    assert _gates() == EXPECTED_GATES


def test_every_listed_gate_exists():
    scripts = _DISPATCHER.parent
    assert [gate for gate in _gates() if not (scripts / gate).is_file()] == []


def test_each_gate_sees_only_its_own_languages_files(stubbed: Path):
    result, calls = _run(stubbed, "a.py", "b.ts", "c.tsx", "notes.md")

    assert result.returncode == 0, result.stdout
    gate_calls = [c for c in calls if not c.startswith("via-")]
    assert gate_calls == [
        "py_organization_check.py a.py",
        "py_silent_except_check.py a.py",
        "py_ceiling_marker_check.py a.py",
        "py_clone_check.py a.py",
        "md_report_check.py notes.md",
        "ts_organization_check.cjs b.ts c.tsx",
        "ts_no_silent_failures_check.cjs b.ts c.tsx",
        "ts_ux_states_check.cjs b.ts c.tsx",
        # A `ts`-tagged Python checker: the tag is what it GRADES, so it is
        # handed the TypeScript files and nothing else.
        "ts_duplicate_block_check.py b.ts c.tsx",
    ]


def test_python_gates_run_under_loregardens_interpreter(stubbed: Path):
    """Both checkers need >=3.11; a bare `python3` resolves against the target
    workspace's PATH, which handed blobert 3.10 and a commit blocked by exit 69."""
    _, calls = _run(stubbed, "a.py")
    assert calls[0] == "via-server-python py_organization_check.py"
    assert calls[2] == "via-server-python py_silent_except_check.py"


def test_a_ts_tagged_python_checker_runs_under_loregardens_interpreter(stubbed: Path):
    """AC10. The dispatcher must choose the interpreter by the checker's FILE
    EXTENSION, not by its language tag.

    Ran before any of this ticket's work depended on it (plan V1): with the tag
    deciding, `ts` routes to node, node runs the `.py` file, and every commit
    touching a `.tsx` in every workspace dies with
    `ReferenceError: print is not defined`, exit 1. The script's own header
    comment already claims the extension is the model ("`md` is the language a
    checker *grades*, not the one it is written in"); this makes it true.
    """
    _, calls = _run(stubbed, "b.tsx")

    assert "via-server-python ts_duplicate_block_check.py" in calls, calls
    assert "ts_duplicate_block_check.py b.tsx" in calls, calls


def test_the_seven_pre_existing_gates_dispatch_exactly_as_before(stubbed: Path):
    """AC10 / spec A7. Extension and tag agree for all seven today, so rekeying
    the dispatch must move none of them: asserted, not assumed away. A `.py`
    checker goes through `server_python.sh`; a `.cjs` one never does."""
    result, calls = _run(stubbed, "a.py", "b.ts", "c.tsx", "notes.md")

    assert result.returncode == 0, result.stdout
    routed = {c.split()[1] for c in calls if c.startswith("via-server-python ")}
    assert routed == {gate for gate in _gates() if gate.endswith(".py")}, calls
    assert [gate for gate in _gates() if gate.endswith(".cjs") and gate in routed] == []


def test_a_gate_with_no_files_of_its_language_is_skipped(stubbed: Path):
    result, calls = _run(stubbed, "notes.txt")
    assert (result.returncode, calls) == (0, [])


def test_scope_flags_reach_every_gate(stubbed: Path):
    result, calls = _run(stubbed, "--repo", "/w", "--scope", "worktree")

    assert result.returncode == 0
    gate_calls = [c for c in calls if not c.startswith("via-")]
    assert gate_calls == [f"{gate} --repo /w --scope worktree" for gate in _gates()]


def test_every_gate_runs_after_one_fails(stubbed: Path):
    result, calls = _run(stubbed, "a.py", "b.ts", exits={"py_organization_check.py": 1})

    assert result.returncode == 1
    assert len([c for c in calls if not c.startswith("via-")]) == len(EXPECTED_GATES) - 1


def test_unavailable_alone_exits_unavailable(stubbed: Path):
    """69 routes to a human; folding it into 1 sends an agent after violations
    that were never found."""
    result, _ = _run(stubbed, "a.py", exits={"py_silent_except_check.py": _EX_UNAVAILABLE})
    assert result.returncode == _EX_UNAVAILABLE


def test_a_real_failure_outranks_an_unavailable_gate(stubbed: Path):
    result, _ = _run(
        stubbed,
        "a.py",
        "b.ts",
        exits={"py_silent_except_check.py": _EX_UNAVAILABLE, "ts_ux_states_check.cjs": 1},
    )
    assert result.returncode == 1


def test_no_node_on_path_is_unavailable_not_failed(stubbed: Path, tmp_path: Path):
    """Without node, bash's 127 would read as a failure for an agent to chase."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("bash", "dirname", "basename"):
        (bin_dir / tool).symlink_to(shutil.which(tool))
    log = stubbed.parent / "gate.log"
    result = subprocess.run(
        ["bash", str(stubbed / _DISPATCHER.name), "b.ts"],
        capture_output=True,
        text=True,
        env={"PATH": str(bin_dir), "HOME": str(tmp_path), "GATE_LOG": str(log)},
        check=False,
    )
    assert result.returncode == _EX_UNAVAILABLE, result.stdout + result.stderr
    assert "ts_ux_states_check.cjs — could not run (no node on PATH" in result.stdout


@pytest.fixture
def no_python_env(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """The real gate scripts in a repo whose server/ has no venv, on a PATH with
    node and git but no uv: what a fresh worktree or another machine looks like."""
    require_commands("node", "git")
    repo = tmp_path / "repo"
    shutil.copytree(_DISPATCHER.parent, repo / ".lefthook" / "scripts")
    (repo / "server").mkdir()
    (repo / "client" / "src").mkdir(parents=True)
    (repo / "client" / "src" / "b.ts").write_text("export const b = 1;\n")
    (repo / "a.py").write_text("a = 1\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("bash", "dirname", "basename", "node", "git", "env"):
        (bin_dir / tool).symlink_to(shutil.which(tool))
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    return repo, {"PATH": str(bin_dir), "HOME": str(tmp_path)}


def test_server_python_without_an_env_is_unavailable(no_python_env):
    """Bash's own 127 read as a violation (lg-workflow-integrity-2111)."""
    repo, env = no_python_env
    result = subprocess.run(
        ["bash", str(repo / ".lefthook" / "scripts" / "server_python.sh"), "-c", "pass"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == _EX_UNAVAILABLE, result.stderr
    assert "uv sync --extra dev" in result.stderr


def test_no_python_env_makes_every_python_backed_gate_unavailable(no_python_env):
    """The real scripts, not stubs: the Python gates and the TS organization
    gate's scope resolver all need the server env. None of them may report a
    failure, which would send the stage's agent after code with nothing wrong."""
    repo, env = no_python_env
    result = subprocess.run(
        ["bash", str(repo / ".lefthook" / "scripts" / _DISPATCHER.name), "a.py", "client/src/b.ts"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    out = result.stdout
    for gate in (
        "py_organization_check.py",
        "py_silent_except_check.py",
        "ts_organization_check.cjs",
    ):
        assert f"{gate} — could not run (exit {_EX_UNAVAILABLE})" in out, out
    assert "failed (exit" not in out, out
    assert result.returncode == _EX_UNAVAILABLE, out


def test_gate_output_reaches_stdout(stubbed: Path, tmp_path: Path):
    """The orchestration runner reports stderr *instead of* stdout when both
    exist, so one gate's warning on stderr would hide another's findings."""
    (stubbed / "ts_ux_states_check.cjs").write_text(
        'console.log("gate: examined 1 file(s) — staged changes");\n'
        'console.error("x.ts:3: finding");\n'
        "process.exit(1);\n"
    )
    result, _ = _run(stubbed, "x.ts")
    assert "x.ts:3: finding" in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize("args", [[], ["--bogus"], ["--repo"]])
def test_bad_invocations_are_usage_errors(args: list[str]):
    result = subprocess.run(
        ["bash", str(_DISPATCHER), *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 2


# --------------------------------------------------------------------------- #
# --all: which workspaces the installers serve
# --------------------------------------------------------------------------- #


@pytest.fixture
def loregarden_root(tmp_path: Path) -> Path:
    root = tmp_path / "loregarden"
    (root / "data").mkdir(parents=True)
    with sqlite3.connect(root / "data" / "loregarden.db") as db:
        db.execute("CREATE TABLE workspaces (slug TEXT, repo_path TEXT, archived_at TEXT)")
        db.executemany(
            "INSERT INTO workspaces VALUES (?, ?, ?)",
            [
                ("loregarden", ".", None),
                ("branch", str(root / ".claude" / "worktrees" / "x"), None),
                ("blobert", str(tmp_path / "blobert"), None),
                ("gone", str(tmp_path / "gone"), "2026-01-01"),
                ("rel", "../rel", None),
            ],
        )
    return root


def _list_roots(loregarden_root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(_ROOT / "scripts" / "list_workspace_roots.py"),
            "--loregarden-root",
            str(loregarden_root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_all_lists_live_workspaces_other_than_loregarden(loregarden_root: Path, tmp_path: Path):
    result = _list_roots(loregarden_root)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"blobert\t{(tmp_path / 'blobert').resolve()}",
        f"rel\t{(tmp_path / 'rel').resolve()}",
    ]


def test_all_without_a_database_fails_loudly(tmp_path: Path):
    """An empty listing would read as "no workspaces" and install nothing."""
    result = _list_roots(tmp_path)
    assert result.returncode == 1
    assert result.stdout == ""
    assert not (tmp_path / "data" / "loregarden.db").exists()
