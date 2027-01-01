"""A gate that could not run must not be reported as a gate that found something.

The three Python gate scripts need 3.11 — `py_string_vocab` reads `ast.Match`
to see `match` statements in graded code, and `py_git_subprocess_check`
evaluates PEP 604 annotations at import. On an older interpreter both raise at
module level, before any file is examined, and exit 1.

Exit 1 is also what a real violation returns, and `gate_runner._run_command`
reads nothing else. So every orchestration transition on a host whose `python3`
predates 3.11 reported a phantom violation and sent the autofix loop to repair
it. The orchestration profiles invoked exactly that bare `python3` (657).

The coverage here is deliberately split so that the one test needing a real old
interpreter is the *least* load-bearing: the refusal, the runner mapping, the
wiring of every entry point, and the profile commands are all asserted without
one. Only "a genuine 3.9 behaves the way the injected version tuple predicts"
depends on the host, and that is the part least likely to drift.
"""

from __future__ import annotations

import ast
import importlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
_LOOP_NODES = (ast.For, ast.While)
import yaml
from loregarden.models.domain import GateOutcome
from loregarden.services.gates import gate_runner
from tests.repo_paths import OWN_CHECKOUT_ROOT

_REPO_ROOT = OWN_CHECKOUT_ROOT
_SCRIPTS = _REPO_ROOT / ".lefthook" / "scripts"

#: The scripts an orchestration profile or lefthook runs directly, each of which
#: crashes at import on an interpreter below the floor.
GUARDED_ENTRY_POINTS = [
    "py_organization_check.py",
    "py_silent_except_check.py",
    "py_git_subprocess_check.py",
    "py_ref_writers_check.py",
    "py_one_home_check.py",
    "py_clone_check.py",
    "md_report_check.py",
    "agent_rules_budget_check.py",
    "gate_scope_json.py",
    "select_pytest_targets.py",
]

#: Modules whose import is what actually raises on an old interpreter. The guard
#: has to run before any of them.
SIBLING_MODULES = {"precommit_git_diff", "py_string_vocab"}


def _guard():
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    return importlib.import_module("gate_python_guard")


def test_the_guard_refuses_an_old_interpreter_with_ex_unavailable() -> None:
    """The refusal carries a code the runner can act on, not just prose."""
    guard = _guard()

    with pytest.raises(SystemExit) as excinfo:
        guard.require_supported_python("py_organization_check.py", version=(3, 9, 7))

    assert excinfo.value.code == guard.EX_UNAVAILABLE


def test_the_refusal_says_it_examined_nothing() -> None:
    """An operator reading the gate output must not read it as a finding.

    Asserted on the claim, not the wording: the message has to name the version
    that ran and the floor it missed, because the usual cause is a `python3` on
    PATH that is not the project's.
    """
    guard = _guard()

    message = guard.format_refusal("py_organization_check.py", (3, 9, 7))

    assert "3.9.7" in message
    assert "3.11" in message
    assert "examined nothing" in message


def test_the_guard_admits_the_interpreter_the_suite_runs_on() -> None:
    """The floor must not be so high it refuses the environment it ships in."""
    guard = _guard()

    guard.require_supported_python("py_organization_check.py")  # must not raise

    assert sys.version_info[:2] >= guard.MIN_PYTHON[:2]


def test_the_guard_runs_on_the_interpreters_it_rejects() -> None:
    """The refusal is worthless if delivering it needs the missing version.

    Parsed under an old grammar rather than executed, because the point is that
    the module carries no syntax the rejected interpreter cannot read. `ast` on
    3.11 cannot emulate a 3.7 parser, so this asserts the narrower property the
    module actually needs: no PEP 604 unions, no `match`, no walrus in it.
    """
    source = (_SCRIPTS / "gate_python_guard.py").read_text()
    tree = ast.parse(source)

    offenders = [
        type(node).__name__
        for node in ast.walk(tree)
        if isinstance(node, (ast.Match, ast.NamedExpr))
        or (isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr))
    ]

    assert offenders == [], offenders


@pytest.mark.parametrize("script_name", GUARDED_ENTRY_POINTS)
def test_every_gate_entry_point_consults_the_guard_before_a_sibling_import(
    script_name: str,
) -> None:
    """Wiring, not intent: a guard imported after the crash is no guard.

    This is what stops the next gate script from quietly skipping the floor —
    the failure mode is silent, because on a 3.11 host an unguarded script
    behaves identically.
    """
    tree = ast.parse((_SCRIPTS / script_name).read_text())

    guard_call_line = min(
        (
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "require_supported_python"
        ),
        default=None,
    )
    sibling_import_line = min(
        (
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module in SIBLING_MODULES
        ),
        default=None,
    )

    assert guard_call_line is not None, f"{script_name} never calls the guard"
    assert sibling_import_line is not None, f"{script_name} imports no guarded sibling"
    assert guard_call_line < sibling_import_line, (
        f"{script_name}: guard at line {guard_call_line} runs after the sibling "
        f"import at line {sibling_import_line}, so the crash happens first"
    )


def test_the_runner_constant_agrees_with_the_guard() -> None:
    """Two constants, one contract. Drift here silently restores the old bug."""
    assert gate_runner.GATE_EX_UNAVAILABLE == _guard().EX_UNAVAILABLE


def _stub_gate(tmp_path: Path, exit_code: int) -> str:
    script = tmp_path / f"stub_{exit_code}.py"
    script.write_text(f"import sys\nsys.stderr.write('stub gate\\n')\nsys.exit({exit_code})\n")
    return f"{sys.executable} {script}"


def test_the_runner_maps_ex_unavailable_to_unavailable(tmp_path: Path) -> None:
    """The mapping, driven through the real `_run_command`."""
    result = gate_runner._run_command(_stub_gate(tmp_path, 69), tmp_path)

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert result.ok is False


def test_the_runner_still_maps_a_plain_failure_to_failed(tmp_path: Path) -> None:
    """The control. Without it the test above passes for a runner that calls
    every non-zero exit unavailable, which would disable gating entirely."""
    result = gate_runner._run_command(_stub_gate(tmp_path, 1), tmp_path)

    assert result.outcome is GateOutcome.FAILED
    assert result.ok is False


@pytest.mark.parametrize("profile", ["default", "loregarden", "blobert"])
def test_orchestration_profiles_route_python_gates_through_the_wrapper(profile: str) -> None:
    """A refusal is the fallback; resolving the right interpreter is the fix.

    `server_python.sh` already resolves `server/.venv/bin/python` (else `uv run
    --project server`), and lefthook has used it all along. The orchestration
    surface called a bare `python3` instead, which is the whole defect.
    """
    config = yaml.safe_load(
        (_REPO_ROOT / "agent_context" / "orchestration" / f"{profile}.yaml").read_text()
    )
    commands = config["gates"]["commands"]

    # The profiles reach the Python gates only through the dispatcher, which
    # runs them under server_python.sh (pinned in test_workspace_gates_dispatcher).
    assert not [c for c in commands if ".lefthook/scripts/py_" in c], commands
    assert any("workspace-gates.sh" in c for c in commands), f"{profile}.yaml runs no gates"


#: The interpreter names probed, and the parametrization the case below runs
#: over. A static tuple, so collection launches nothing: resolving these is the
#: session fixture's job, once.
OLD_INTERPRETER_NAMES = ("python3.8", "python3.9", "python3.10")

#: Seconds, for one case of the host-dependent test below — one interpreter
#: launching one entry-point script. Provenance: the suite's per-test ceiling is
#: set in server/pyproject.toml [tool.pytest.ini_options] timeout, and it is set
#: there against the longest stall measured here — on 2026-11-23 all four xdist
#: workers stalled at once and the tests they held failed together at 182-187s.
#: A stalled worker fails whatever test it is holding, so this budget outlasts
#: that stall and still stays under the global 300s ceiling: a case that trips
#: it is hung, not merely queued behind a stall. That ceiling reaches ~3,000
#: tests, which is why this case names its own (lg-carry-product-831); it was
#: re-decided once, against the same stall, by lg-carry-product-3289.
OLD_INTERPRETER_CASE_TIMEOUT_SECONDS = 240


@pytest.fixture(name="old_interpreters", scope="session")
def old_interpreters_fixture() -> dict[str, str]:
    """Each sub-3.11 interpreter on PATH by name, as the binary rather than its launcher.

    Probed once per session, and each probe reports `sys.executable`: a
    `python3.x` on PATH can be a pyenv shim, which re-resolves its version on
    every call — ~6s a call on a loaded host, paid per interpreter per
    parametrized script until one case passed pytest's timeout — the ceiling
    then was 120, since raised (lg-carry-product-3289).
    """
    found = {}
    for name in OLD_INTERPRETER_NAMES:
        path = shutil.which(name)
        if path is None:
            continue
        probe = subprocess.run(
            [path, "-c", "import sys; print(sys.version_info[:2] < (3, 11), sys.executable)"],
            capture_output=True,
            text=True,
            check=False,
        )
        is_old, _, executable = probe.stdout.strip().partition(" ")
        if is_old == "True" and executable:
            found[name] = executable
    return found


@pytest.mark.timeout(OLD_INTERPRETER_CASE_TIMEOUT_SECONDS)
@pytest.mark.parametrize("script_name", GUARDED_ENTRY_POINTS)
@pytest.mark.parametrize("interpreter_name", OLD_INTERPRETER_NAMES)
def test_a_real_old_interpreter_refuses_rather_than_crashing(
    interpreter_name: str, script_name: str, tmp_path: Path, old_interpreters: dict[str, str]
) -> None:
    """End to end, on a genuine sub-3.11 interpreter when the host has one.

    This is the only host-dependent test here, and deliberately the one carrying
    the least weight — everything it would catch except "a real old interpreter
    matches the injected tuple" is already asserted deterministically above.

    One interpreter x one script per case. The body used to loop every
    interpreter the host had inside a single case, so the work per case scaled
    with the host's interpreter count against one timeout, and three launches
    of a pyenv shim could spend the whole budget before the first assertion
    (lg-carry-product-831).
    """
    interpreter = old_interpreters.get(interpreter_name)
    if interpreter is None:
        pytest.skip(f"host has no {interpreter_name} below 3.11; the deterministic tests cover it")

    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)

    completed = subprocess.run(
        [
            interpreter,
            str(_SCRIPTS / script_name),
            "--repo",
            str(tmp_path),
            "--scope",
            "worktree",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == _guard().EX_UNAVAILABLE, (
        f"{script_name} under {interpreter}: exit {completed.returncode}\n{completed.stderr}"
    )
    assert "Traceback" not in completed.stderr, completed.stderr


# --------------------------------------------------------------------------- #
# C2 (lg-carry-product-831) — this module's own shape is the fix
#
# The 120 s ceiling did not fail because the guard is slow. It failed because
# one parametrized case paid N subprocess launches: the body looped every
# interpreter on PATH while the function was parametrized over 8 entry points,
# so the work per case scaled with the host's interpreter count against a single
# budget. The failure that reached the title was a stalled xdist worker
# (ci.yml:131-139, four workers at 182-187 s on 2026-11-23), which fails
# whatever test it holds; no test run can demonstrate its absence. What *is*
# provable is that a case's work no longer scales with N, and that the case
# carries a budget somebody chose on purpose.
#
# These read this module's own source, because the structure is the deliverable.
# --------------------------------------------------------------------------- #

_THIS_MODULE = Path(__file__)
_OLD_INTERPRETER_TEST = "test_a_real_old_interpreter_refuses_rather_than_crashing"


def _own_tree() -> ast.Module:
    return ast.parse(_THIS_MODULE.read_text(encoding="utf-8"))


def _own_function(name: str) -> ast.FunctionDef:
    return next(
        node for node in _own_tree().body if isinstance(node, _FUNCTION_NODES) and node.name == name
    )


def _decorator_calls(function: ast.FunctionDef, attribute: str) -> list[ast.Call]:
    return [
        node
        for node in function.decorator_list
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == attribute
    ]


def test_the_old_interpreter_case_launches_one_interpreter_and_one_script() -> None:
    """C2a. No loop in the body: one case is one interpreter x one entry point."""
    function = _own_function(_OLD_INTERPRETER_TEST)

    loops = [node for node in ast.walk(function) if isinstance(node, _LOOP_NODES)]
    assert loops == [], (
        "a loop in the body makes one case pay N launches against one timeout; "
        "move the interpreter into the parametrization instead"
    )

    argnames = []
    for call in _decorator_calls(function, "parametrize"):
        first = call.args[0]
        assert isinstance(first, ast.Constant), ast.dump(first)
        argnames.extend(part.strip() for part in first.value.split(","))
    assert len(argnames) >= 2, f"parametrized over {argnames}; the interpreter must be one of them"
    assert any("script" in name for name in argnames), argnames
    assert any("interpreter" in name or "python" in name for name in argnames), argnames


def test_the_interpreter_probe_still_happens_once_per_session() -> None:
    """C2a. Collection must probe nothing: a pyenv shim re-resolves per call."""
    fixture = _own_function("old_interpreters_fixture")
    (call,) = _decorator_calls(fixture, "fixture")
    scopes = [kw.value.value for kw in call.keywords if kw.arg == "scope"]

    assert scopes == ["session"], ast.dump(call)


def _case_timeout_name() -> str:
    """The constant the case's timeout mark reads, which must not be a literal."""
    (mark,) = _decorator_calls(_own_function(_OLD_INTERPRETER_TEST), "timeout")
    (argument,) = mark.args

    assert isinstance(argument, ast.Name), (
        "the per-case budget must come from a named module constant, so the "
        "number is written once and can carry its provenance"
    )
    return argument.id


def test_the_case_carries_an_explicit_per_case_budget() -> None:
    """C2b. The global ceiling reaches ~3,000 tests; this case names its own."""
    name = _case_timeout_name()
    value = globals()[name]

    assert isinstance(value, int) and value > 0, value


def test_the_budget_is_written_once_and_says_where_it_came_from() -> None:
    """C2b. One number in two places with nothing tying them is the smell.

    lg-carry-product-831 landed this test against ci.yml's `--timeout 300`,
    which was the second copy of the ceiling at the time. lg-carry-product-3289
    deleted that override and made `server/pyproject.toml`'s ini the one place
    the ceiling is set, so this assertion is MIGRATED to the new authority rather
    than deleted: the guarantee it carries — that this budget's comment says
    where its number came from — is unchanged, and the authority it must name is
    not. Weakening it to a pattern any comment passes would retire the guarantee
    while leaving a green test in its place.
    """
    name = _case_timeout_name()
    source = _THIS_MODULE.read_text(encoding="utf-8")
    value = globals()[name]

    occurrences = re.findall(rf"(?<![\w.]){value}(?![\w.])", source)
    assert len(occurrences) == 1, f"{value} is written {len(occurrences)} times; write it once"

    lines = source.splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith(f"{name}"))
    comment = []
    for line in reversed(lines[:index]):
        if not line.strip().startswith("#"):
            break
        comment.append(line)
    provenance = "\n".join(comment)

    assert "server/pyproject.toml" in provenance, provenance
    assert "[tool.pytest.ini_options]" in provenance, provenance
    assert "2026-11-23" in provenance, provenance
    assert "182-187" in provenance, provenance
    # The sentence lg-carry-product-831 wrote - "the global ceiling ... is not
    # this ticket's to re-decide" - is false now that 3289 re-decided it, and a
    # comment that kept it would pass every assertion above while telling the
    # next reader the opposite of what happened.
    assert "not this ticket's to re-decide" not in provenance, provenance
