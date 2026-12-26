"""The stage-end gate refuses a slow changed test and runs the whole-tree guards.

`.lefthook/scripts/stage_test_budget.py` runs when a test-writing or implementing
stage finishes. The end-to-end half drives the real script against a scratch
checkout whose pytest loads the real `tests/slow_test_ceiling.py` with its clock
swapped for one each test advances, so "a 3 s test" costs no wall time and the
verdict is the same on any machine. The rest drives `check` with a recording
runner, for the paths a real pytest cannot be made to take on demand.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

_SCRIPT = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "stage_test_budget.py"
_PLUGIN = OWN_CHECKOUT_ROOT / "server" / "tests" / "slow_test_ceiling.py"


def _load():
    spec = importlib.util.spec_from_file_location("stage_test_budget", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


budget = _load()

#: The scratch checkout's conftest: the real ceiling plugin, on a clock the tests move.
_CONFTEST = f"""
import importlib.util
import types

import pytest

_spec = importlib.util.spec_from_file_location("ceiling_under_test", {str(_PLUGIN)!r})
ceiling = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ceiling)


class Clock:
    now = 0.0


CLOCK = Clock()
ceiling.time = types.SimpleNamespace(perf_counter=lambda: CLOCK.now)


def pytest_configure(config):
    ceiling.register(config, [], environ={{}})


@pytest.fixture
def clock():
    return CLOCK
"""

_CHANGED = """
import pytest


def test_fast(clock):
    clock.now += 0.25


def test_slow(clock):
    clock.now += 3.0


@pytest.mark.slow(reason="decided: it builds the whole template")
def test_marked_slow(clock):
    clock.now += 3.0


def test_red_before_implementation(clock):
    assert False, "red on purpose: the implementation does not exist yet"
"""


#: A worktree's hook run exports these; a scratch repository must not inherit them.
_GIT_ENV = {
    key: value
    for key, value in os.environ.items()
    if key not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        cwd=repo,
        env=_GIT_ENV,
        check=True,
        capture_output=True,
    )


def _args(repo: Path, stage: str) -> argparse.Namespace:
    return budget.parse_args(["--repo", str(repo), "--scope", "worktree", "--from-stage", stage])


@pytest.fixture(scope="module")
def checkout(tmp_path_factory) -> Path:
    """A committed base holding the guards and conftest, and one uncommitted test file."""
    repo = tmp_path_factory.mktemp("checkout")
    tests = repo / "server" / "tests"
    tests.mkdir(parents=True)
    (repo / "server" / "conftest.py").write_text(_CONFTEST)
    for guard in budget.GUARD_TESTS:
        (repo / "server" / guard).write_text("def test_guard():\n    pass\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    (tests / "test_new.py").write_text(_CHANGED)
    return repo


@pytest.fixture(scope="module")
def refused(checkout, tmp_path_factory) -> tuple[int, str]:
    """The real script's verdict on the checkout, from an implementing stage."""
    env_python = [sys.executable, "-m", "pytest"]
    out = tmp_path_factory.mktemp("out") / "stdout.txt"
    with out.open("w") as stream:
        saved, sys.stdout = sys.stdout, stream
        try:
            code = budget.check(_args(checkout, "implement"), pytest_cmd=env_python)
        finally:
            sys.stdout = saved
    return code, out.read_text()


def test_a_slow_changed_test_refuses_the_stage_naming_it_its_time_and_the_rule(refused):
    code, output = refused
    assert code == 1, output
    assert "tests/test_new.py::test_slow: 3.00s" in output
    assert f"over the {budget.STAGE_TEST_BUDGET_SECONDS:g}s stage budget" in output
    assert "keep each test well under 1 s" in output


def test_a_fast_or_slow_marked_or_red_test_is_not_refused(refused):
    _, output = refused
    refused_lines = output.split("stage budget (setup + call", 1)[1]
    for name in ("test_fast", "test_marked_slow", "test_red_before_implementation"):
        assert f"test_new.py::{name}:" not in refused_lines
    assert "test_marked_slow took 3.00s; exempt (slow-marked)" in output


def test_the_guard_tests_ran_first(refused):
    _, output = refused
    guards = ", ".join(budget.GUARD_TESTS)
    assert f"guard tests passed ({guards})" in output
    assert output.index("guard tests passed") < output.index("test_new.py::test_slow")


class _Recorder:
    """A runner that records each pytest it was asked for and answers from a script."""

    def __init__(self, *answers: tuple[int, str, dict | None]) -> None:
        self.calls: list[list[str]] = []
        self.envs: list[dict] = []
        self._answers = list(answers)

    def __call__(self, argv, cwd, env):
        self.calls.append(list(argv))
        self.envs.append(dict(env))
        code, stdout, record = self._answers.pop(0)
        if record is not None:
            Path(env[budget.RECORD_ENV]).write_text(json.dumps(record))
        return subprocess.CompletedProcess(argv, code, stdout, "")


def _fast_record(seconds: float) -> dict:
    return {"tests/test_new.py::test_one": {"seconds": seconds, "exempt": False}}


def test_a_fast_changed_test_passes_after_the_guards(checkout, capsys):
    runner = _Recorder((0, "", None), (0, "", _fast_record(0.4)))
    code = budget.check(_args(checkout, "test-design"), pytest_cmd=["pytest"], run=runner)
    assert code == 0, capsys.readouterr().out
    assert runner.calls[0][-len(budget.GUARD_TESTS) :] == list(budget.GUARD_TESTS)
    assert runner.calls[1][-1] == "tests/test_new.py"
    assert "--durations=0" in runner.calls[1]
    assert "1 changed test(s) within" in capsys.readouterr().out


def test_a_failing_guard_test_refuses_the_stage_before_timing_anything(checkout, capsys):
    runner = _Recorder((1, "FAILED tests/test_repo_paths.py::test_no_test_finds", None))
    code = budget.check(_args(checkout, "backend-impl"), pytest_cmd=["pytest"], run=runner)
    assert code == 1
    assert len(runner.calls) == 1
    assert "tests.repo_paths.REPO_ROOT" in capsys.readouterr().out


@pytest.mark.parametrize(
    "answers",
    [
        pytest.param([(4, "usage error", None)], id="guards-could-not-run"),
        pytest.param([(0, "", None), (3, "internal error", None)], id="changed-could-not-run"),
        pytest.param([(0, "", None), (0, "", None)], id="no-timing-record"),
    ],
)
def test_a_check_that_could_not_run_is_unavailable_never_a_pass(checkout, answers):
    runner = _Recorder(*answers)
    code = budget.check(_args(checkout, "implement"), pytest_cmd=["pytest"], run=runner)
    assert code == budget.EX_UNAVAILABLE


def test_no_environment_to_run_pytest_in_is_unavailable(checkout, monkeypatch):
    monkeypatch.setattr(budget, "find_pytest", lambda server: None)
    assert budget.check(_args(checkout, "implement")) == budget.EX_UNAVAILABLE


def test_a_stage_that_writes_no_tests_is_not_judged(checkout, capsys):
    runner = _Recorder()
    assert budget.check(_args(checkout, "review"), pytest_cmd=["pytest"], run=runner) == 0
    assert runner.calls == []
    assert "not judged" in capsys.readouterr().out


_UNCOLLECTED = "ERROR tests/test_new.py - ModuleNotFoundError: No module named 'feature'\n"


def test_an_uncollectable_red_test_passes_a_test_writing_stage(checkout, capsys):
    runner = _Recorder((0, "", None), (1, _UNCOLLECTED, {}))
    assert budget.check(_args(checkout, "test-design"), pytest_cmd=["pytest"], run=runner) == 0
    assert "do not collect yet: tests/test_new.py" in capsys.readouterr().out


def test_an_uncollectable_test_refuses_an_implementing_stage(checkout, capsys):
    runner = _Recorder((0, "", None), (1, _UNCOLLECTED, {}))
    assert budget.check(_args(checkout, "implement"), pytest_cmd=["pytest"], run=runner) == 1
    assert "do not collect" in capsys.readouterr().out


def test_tests_outside_the_changed_files_are_not_judged():
    timings = [
        budget.Timing("tests/test_other.py::test_slow", 9.0, False),
        budget.Timing("tests/test_new.py::test_slow", 2.5, False),
    ]
    verdict = budget.judge(timings, ["tests/test_new.py"], "")
    assert [timing.nodeid for timing in verdict.over] == ["tests/test_new.py::test_slow"]


def test_every_pytest_is_pinned_to_the_repo_it_was_told_to_judge(checkout, monkeypatch, capsys):
    """An inherited `LOREGARDEN_REPO_ROOT` must not redirect the gate's pytest.

    `tests/repo_paths.find_repo_root` reads that variable before it walks up from
    the test file, and the ambient one names whoever launched the stage: the
    server exports the primary checkout, and `mutation_changed_lines.driver_env`
    sets its own. Inherited, it made a worktree stage judge another tree and
    report five failures and fifteen collection errors for files that were green
    in the worktree it was grading (lg-hive-office-2872, 166004c48d).
    """
    monkeypatch.setenv(budget.REPO_ROOT_ENV, "/somewhere/else/entirely")
    runner = _Recorder((0, "", None), (0, "", _fast_record(0.4)))
    code = budget.check(_args(checkout, "implement"), pytest_cmd=["pytest"], run=runner)
    assert code == 0, capsys.readouterr().out
    assert [env[budget.REPO_ROOT_ENV] for env in runner.envs] == [str(checkout)] * 2
