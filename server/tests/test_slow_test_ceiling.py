"""The per-test ceiling fails a slow unmarked test, and nothing else.

Exercised on a real pytest run over a fixture file, in a subprocess: the plugin
changes report outcomes, which a run can only observe from outside itself.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from tests import slow_test_ceiling
from tests.repo_paths import OWN_CHECKOUT_ROOT

# OWN_CHECKOUT_ROOT, not REPO_ROOT: this module is branch-owned. The nested
# pytest PYTHONPATH and the source pin below must read this checkout's copy,
# not whichever tree LOREGARDEN_REPO_ROOT names.
SERVER = OWN_CHECKOUT_ROOT / "server"

FIXTURE_CONFTEST = """
import pytest
from tests import slow_test_ceiling

slow_test_ceiling.CEILING_SECONDS = 0.1
slow_test_ceiling.load_factor = lambda: 1.0

# Pin only test_fast: the plugin times via slow_test_ceiling.time.perf_counter,
# while pytest junit still records wall clock. Other lookups stay on the real clock.
_REAL_TIME = slow_test_ceiling.time
_PIN_FAST = False


class _FixtureClock:
    def perf_counter(self):
        if _PIN_FAST:
            return 0.0
        return _REAL_TIME.perf_counter()

    def __getattr__(self, name):
        return getattr(_REAL_TIME, name)


slow_test_ceiling.time = _FixtureClock()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    # Wrapper, not firstresult: replacing the protocol would skip the default
    # run and pytest-rerunfailures' warm rerun of a ceiling breach.
    global _PIN_FAST
    _PIN_FAST = item.name == "test_fast"
    try:
        yield
    finally:
        _PIN_FAST = False


def pytest_configure(config):
    slow_test_ceiling.register(config, ["test_fixture.py::test_slow_and_inherited"])
"""

FIXTURE_TESTS = """
import time
from pathlib import Path

import pytest


def _first_time(name):
    marker = Path(name)
    if marker.exists():
        return False
    marker.write_text("seen")
    return True


@pytest.fixture
def slow_function_fixture():
    time.sleep(0.3)


@pytest.fixture
def fast_function_fixture():
    pass


@pytest.fixture(scope="module")
def slow_module_fixture():
    time.sleep(0.3)


@pytest.fixture(scope="module")
def slow_lazy_module_fixture():
    time.sleep(0.3)


@pytest.fixture
def function_fixture_requesting_a_slow_module_one(request):
    request.getfixturevalue("slow_lazy_module_fixture")


def test_fast():
    time.sleep(0.2)


def test_slow_and_unmarked():
    time.sleep(0.3)


def test_slow_in_a_function_fixture(slow_function_fixture):
    pass


def test_slow_only_in_a_module_fixture(slow_module_fixture):
    pass


def test_slow_only_in_a_module_fixture_a_function_fixture_requested(
    function_fixture_requesting_a_slow_module_one,
):
    pass


def test_fixture_requested_during_the_call(request):
    request.getfixturevalue("fast_function_fixture")


@pytest.mark.slow(reason="it sleeps on purpose")
def test_slow_and_marked():
    time.sleep(0.3)


@pytest.mark.slow(reason="   ")
def test_marked_with_a_blank_reason():
    pass


@pytest.mark.slow
def test_marked_with_no_reason():
    pass


def test_slow_and_inherited():
    time.sleep(0.3)


def test_slow_and_already_failing():
    time.sleep(0.3)
    assert False, "its own failure"


def test_slow_only_the_first_time():
    if _first_time("slow-once"):
        time.sleep(0.3)


def test_failing_only_the_first_time():
    assert not _first_time("fail-once"), "a flaky assertion"
"""


def _run(
    tmp_path: Path, extra_env: dict[str, str], extra_args: tuple[str, ...] = ()
) -> tuple[dict[str, ET.Element], str]:
    (tmp_path / "conftest.py").write_text(FIXTURE_CONFTEST)
    (tmp_path / "test_fixture.py").write_text(FIXTURE_TESTS)
    junit = tmp_path / "junit.xml"
    env = {k: v for k, v in os.environ.items() if k not in {"MUTANT_UNDER_TEST", "CI"}}
    env["PYTHONPATH"] = str(SERVER)
    env.update(extra_env)
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:xdist",
            f"--junitxml={junit}",
            *extra_args,
            "--rootdir",
            str(tmp_path),
            str(tmp_path),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if not junit.exists():
        return {}, run.stdout + run.stderr
    cases = ET.parse(junit).getroot().iter("testcase")
    return {case.get("name"): case for case in cases}, run.stdout


BUDGET_CONFTEST = """
from tests import slow_test_ceiling

slow_test_ceiling.MODULE_SETUP_BUDGET_SECONDS = 0.5
slow_test_ceiling.load_factor = lambda: 1.0


def pytest_configure(config):
    slow_test_ceiling.register(config, [])
"""

#: Four tests at 0.2s of function-scoped setup each: 0.8s, over a 0.5s budget,
#: and no worker of two sees more than 0.4s of it on its own.
BUDGET_OVER = """
import time

import pytest


@pytest.fixture
def rebuilt_per_test():
    time.sleep(0.2)


@pytest.mark.parametrize("n", range(4))
def test_reads_the_same_build(rebuilt_per_test, n):
    pass
"""

#: The same four builds, each test marked slow: left out of the sum.
BUDGET_MARKED = """
import time

import pytest


@pytest.fixture
def rebuilt_per_test():
    time.sleep(0.2)


@pytest.mark.slow(reason="each test needs its own build, on purpose")
@pytest.mark.parametrize("n", range(4))
def test_reads_its_own_build(rebuilt_per_test, n):
    pass
"""

BUDGET_UNDER = """
def test_needs_nothing():
    pass
"""


def _run_budget(
    tmp_path: Path, extra_env: dict[str, str], workers: tuple[str, ...]
) -> subprocess.CompletedProcess:
    """The budget fixtures, under ``workers`` (``-n 2`` makes the sum cross workers)."""
    (tmp_path / "conftest.py").write_text(BUDGET_CONFTEST)
    (tmp_path / "test_over.py").write_text(BUDGET_OVER)
    (tmp_path / "test_marked.py").write_text(BUDGET_MARKED)
    (tmp_path / "test_under.py").write_text(BUDGET_UNDER)
    env = {k: v for k, v in os.environ.items() if k not in {"MUTANT_UNDER_TEST", "CI"}}
    env["PYTHONPATH"] = str(SERVER)
    env.update(extra_env)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            *workers,
            "--rootdir",
            str(tmp_path),
            str(tmp_path),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _failure(case: ET.Element) -> str | None:
    for tag in ("failure", "error"):
        element = case.find(tag)
        if element is not None:
            return f"{element.get('message', '')}\n{element.text or ''}"
    return None


@pytest.fixture(scope="module")
def enforced(tmp_path_factory) -> dict[str, ET.Element]:
    """A CI run: GitHub Actions sets CI=true, and only there does the ceiling fail."""
    return _run(tmp_path_factory.mktemp("enforced"), {"CI": "true"})[0]


@pytest.fixture(scope="module")
def under_mutmut(tmp_path_factory) -> dict[str, ET.Element]:
    env = {"CI": "true", "MUTANT_UNDER_TEST": "stats"}
    return _run(tmp_path_factory.mktemp("mutmut"), env)[0]


@pytest.fixture(scope="module")
def local(tmp_path_factory) -> tuple[dict[str, ET.Element], str]:
    return _run(tmp_path_factory.mktemp("local"), {})


def test_an_unmarked_test_over_the_ceiling_fails_with_its_time_and_the_ceiling(enforced):
    failure = _failure(enforced["test_slow_and_unmarked"])

    assert failure is not None
    assert "test_fixture.py::test_slow_and_unmarked took 0." in failure
    assert "per-test ceiling of 0.10s" in failure


def test_a_breach_names_where_the_test_was_while_over_the_ceiling(enforced):
    """A stall that does not reproduce must still say where it was: the
    message carries the test thread's stack, sampled once it was over."""
    failure = _failure(enforced["test_slow_and_unmarked"]) or ""

    assert "Where it was while over the ceiling" in failure
    assert "in test_slow_and_unmarked" in failure
    assert "time.sleep(0.3)" in failure


def test_a_test_under_the_ceiling_is_never_sampled():
    watch = slow_test_ceiling.StackWatch()
    watch.arm(elapsed=0.0, deadline=5.0)

    assert watch.disarm() == []


def test_a_function_fixture_counts_toward_the_test(enforced):
    assert "took" in (_failure(enforced["test_slow_in_a_function_fixture"]) or "")


@pytest.mark.parametrize(
    "name",
    [
        "test_fast",
        "test_slow_and_marked",
        "test_slow_and_inherited",
        "test_slow_only_in_a_module_fixture",
        "test_fixture_requested_during_the_call",
    ],
)
def test_what_the_ceiling_passes(enforced, name):
    assert _failure(enforced[name]) is None


def test_ci_fast_pass_holds_when_junit_time_is_over_the_ceiling(enforced):
    """AC5/AC8: the pass is against a stall, not an empty body. Junit time is
    wall clock of the case already returned; the plugin clock pin must not
    rewrite it. A first-attempt-only stall leaves that case under 0.10s."""
    case = enforced["test_fast"]

    assert _failure(case) is None
    assert float(case.get("time")) > 0.10


@pytest.mark.parametrize("name", ["test_marked_with_a_blank_reason", "test_marked_with_no_reason"])
def test_the_slow_marker_needs_a_non_empty_reason(enforced, name):
    assert "needs a non-empty reason" in (_failure(enforced[name]) or "")


def test_a_failing_test_keeps_its_own_failure(enforced):
    failure = _failure(enforced["test_slow_and_already_failing"]) or ""

    assert "its own failure" in failure
    assert "per-test ceiling" not in failure


def test_mutmut_runs_are_not_timed(under_mutmut):
    assert _failure(under_mutmut["test_slow_and_unmarked"]) is None


def test_the_ceiling_scales_with_load_per_core_and_never_below_one():
    assert slow_test_ceiling.load_factor(lambda: (16.0, 0, 0), lambda: 8) == 2.0
    assert slow_test_ceiling.load_factor(lambda: (1.0, 0, 0), lambda: 8) == 1.0


def test_off_ci_an_overrun_is_reported_in_the_summary_and_fails_nothing(local):
    cases, stdout = local

    assert _failure(cases["test_slow_and_unmarked"]) is None
    assert "tests over the per-test ceiling" in stdout
    assert "test_fixture.py::test_slow_and_unmarked took" in stdout
    assert "test_slow_and_marked took" not in stdout


def test_a_module_fixture_requested_from_a_function_fixture_is_not_the_tests_cost(local):
    """Read off CI, where nothing is rerun: in CI the warm rerun finds the module
    fixture already built and would pass the test either way."""
    _, stdout = local

    assert "test_slow_in_a_function_fixture took" in stdout
    assert "test_slow_only_in_a_module_fixture_a_function_fixture_requested took" not in stdout


def test_off_ci_a_blank_reason_still_fails(local):
    cases, _ = local

    assert "needs a non-empty reason" in (_failure(cases["test_marked_with_a_blank_reason"]) or "")


def test_a_breach_that_does_not_repeat_on_the_warm_rerun_passes(enforced):
    assert _failure(enforced["test_slow_only_the_first_time"]) is None


def test_only_a_breach_is_rerun_never_a_failing_assertion(enforced):
    assert "a flaky assertion" in (_failure(enforced["test_failing_only_the_first_time"]) or "")


def test_ci_refuses_to_enforce_without_the_rerun(tmp_path):
    cases, output = _run(tmp_path, {"CI": "true"}, ("-p", "no:rerunfailures"))

    assert cases == {}
    assert "pytest-rerunfailures is not installed" in output


def _spent_on_test_over(output: str) -> float:
    """The setup seconds the report gives `test_over.py`, read off its own line.

    Its four 0.2s sleeps sum to 0.8s, and a sleep never returns early, so the
    sum is at least that; under load each one overshoots, and the two-decimal
    report read 0.91 on 2026-12-17 under a full suite. A bound, not a prefix:
    `"spent 0.8"` matched 0.80-0.84 and nothing else, so it measured the
    machine's load. Under 1.6 rules out a sum that counted the module twice.
    """
    match = re.search(r"test_over\.py: its tests spent (\d+\.\d+)s", output)
    assert match, output
    return float(match.group(1))


@pytest.fixture(scope="module")
def budget_in_ci(tmp_path_factory) -> subprocess.CompletedProcess:
    return _run_budget(tmp_path_factory.mktemp("budget-ci"), {"CI": "true"}, ("-n", "2"))


def test_a_module_over_the_setup_budget_fails_the_run_in_ci(budget_in_ci):
    """Every test passed and each stayed under the ceiling: the run fails on the
    module's sum, which only the controller sees whole."""
    output = budget_in_ci.stdout

    assert "9 passed" in output and "failed" not in output
    assert budget_in_ci.returncode == 1, output
    assert "modules over the per-module setup budget (these fail the run)" in output
    assert 0.8 <= _spent_on_test_over(output) < 1.6
    assert "per-module budget of 0.50s" in output


def test_the_setup_budget_leaves_out_slow_tests_and_modules_under_it(budget_in_ci):
    output = budget_in_ci.stdout

    assert "test_marked.py" not in output
    assert "test_under.py" not in output


@pytest.mark.slow(reason="starts a real pytest whose four 0.2s fixture builds already spend 0.8s")
def test_off_ci_a_module_over_the_budget_is_reported_and_fails_nothing(tmp_path):
    run = _run_budget(tmp_path, {}, ("-p", "no:xdist"))

    assert run.returncode == 0, run.stdout
    assert "modules over the per-module setup budget (reported; CI fails these)" in run.stdout
    assert 0.8 <= _spent_on_test_over(run.stdout) < 1.6


def test_the_python_fixture_still_pins_the_racing_ceiling():
    """AC5/AC7: a wider ceiling, an unpinned load factor, or an extra pytest
    subprocess would let a stalled test_fast pass without judging 0.10s."""
    source = (OWN_CHECKOUT_ROOT / "server/tests/test_slow_test_ceiling.py").read_text()

    assert "slow_test_ceiling.CEILING_SECONDS = 0.1" in source
    assert "slow_test_ceiling.load_factor = lambda: 1.0" in source
    # CI, mutmut, local, and the no-rerunfailures refusal. A fifth spawn is
    # the unpinned control the spec refused.
    run_calls = 0
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Call(func=ast.Name(id="_run")):
                run_calls += 1
    assert run_calls == 4
