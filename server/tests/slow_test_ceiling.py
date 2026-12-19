"""A test over the per-test ceiling fails, unless it says why it has to be slow.

The suite went from ~9 minutes to over an hour on one machine and nothing failed
along the way: each slow test arrived on its own, a few seconds at a time, and a
few seconds is never worth a red build. This makes it one. A test whose own time
passes ``CEILING_SECONDS`` fails with its measured time and the ceiling, unless:

* it carries ``@pytest.mark.slow(reason="...")``, a decision someone wrote down
  next to the test, with a reason that is not blank; or
* it is in ``tests/slow_test_ratchet.py``, the slow tests that were already there
  when this landed. That list may only shrink (``test_slow_test_ratchet.py``).

**What is timed.** The call, plus the setup of the test's *function-scoped*
fixtures. Those are the test's own cost: a fixture it asks for is paid on every
test that asks. Session- and module-scoped setup is not counted, since it lands
on whichever test happens to run first and would fail that one at random; that
holds for one a function fixture requests from its body too (each fixture is
charged its own setup, less what it requested).
Teardown is not counted either (pytest has no hook that brackets one fixture's
finalizer); a slow teardown shows in the CI profile instead.

**The ceiling, and why 5 s.** Measured on 2026-11-26 from the CI server-suite
profiles of three runs after the test speedups (``profile-server-{1..4}`` of runs
45819701261, 45818593089, 45817899729; 15,484 distinct test ids), taking each
test's slowest setup+call across the runs: p50 0.07 s, p90 0.45 s, p99 2.27 s,
p99.9 7.57 s; 48 tests over 5 s. A typical test has 10x headroom over p90, and
the tests above it are the tail this is meant to stop growing.

**A breach fails only if it repeats.** One CI run's time for one test is not a
measurement of that test. In merge-queue run 45873876092 the shard medians sat
at 0.8-1.1x their baselines while the slowest 1% of tests ran 2.6-5.8x theirs:
``test_no_start_path_reads_the_profiles_stated_driver``, 1.9-2.0 s in every
profiled run, took 6.45 s. The cost is first-touch work (a module imported
lazily, a cold file cache, git under contention) landing on whichever test meets
it first, so it is neither the test's own nor the runner's, and neither the
load factor nor the run's median would have seen it. So a test over the ceiling
raises ``SlowTestCeilingExceeded`` and is run once more, warm, through
pytest-rerunfailures (``flaky(reruns=1, only_rerun=...)``, added to each item in
CI); it fails only if the rerun is over too. Only this error is rerun: every
other failure stays a hard failure, so no flaky assertion hides behind it.

**Where it fails: CI only.** Wall clock on a developer machine is noisy
(``lore_eden.testing.pytest_profile`` reports rather than fails for exactly this
reason), and this one routinely runs several suites at once. A gate that flakes
teaches everyone to re-run it. So the ceiling *fails* a test only where the noise
is lowest, a CI runner (``CI=true``, which GitHub Actions sets), and everywhere
else it *reports*: the same message, listed in the terminal summary, failing
nothing. CI runs every test on every PR, so nothing slow gets past it; the local
report is how you find out before you push. Even in CI the ceiling is scaled by
the run queue per core, ``CEILING_SECONDS * max(1, load1 / cpus)``, so a runner
oversubscribed by its own workers gets headroom and an idle one the plain 5 s.

**Where the time went.** A breach that cannot be reproduced is a claim nobody
can check: ``test_random_nested_claims_never_deadlock_or_overbook[2]`` took
12.56 s in one CI run and again on its warm rerun (0.4-0.7 s in every other
profiled run, 180 local runs under load never past 0.73 s), and nothing said
where those seconds went. So a watchdog thread samples the test's own stack
when it crosses the ceiling and twice more while it stays over, and the breach
message carries those samples: a busy wait on a SQLite lock, a subprocess, a
`time.sleep` or plain Python each name themselves.

**The per-module setup budget.** A fixture rebuilt for every test can stay under
the ceiling on each and still cost minutes: ``test_agent_run_stats_adversarial``
wrote 480 runs through the app for each of 96 grid tests, ~1.5 s apiece and
148 s of one CI run (run 48884112460), when every one of them read the same
rows. So the function-scoped setup of a module's tests is also summed, across
xdist workers, and a module over ``MODULE_SETUP_BUDGET_SECONDS`` fails the run in
CI and is reported elsewhere, naming the module and its sum. Why 30 s: in that
run no other module's setup, *all* scopes counted, came to more than 25 s
(``test_reads_write_nothing``, nearly all of it one session-scoped build this
does not count), so a module over 30 s of its own is repeating work. The budget
scales with the load factor as the ceiling does; a test marked ``slow`` or
inherited is left out of its module's sum, as it is out of the ceiling. A module
whose tests each need their own expensive state builds it once into a template
and copies it per test (``tests/db_templates.py``, ``tests/prod_shape_templates.py``).

A blank or missing ``reason`` fails everywhere: that is not a timing question.

**The record a stage gate reads.** With ``$LOREGARDEN_TEST_SECONDS_FILE`` set, the
controller writes each test's timed seconds (the same quantity as above) and
whether the ceiling exempts it (``slow``-marked or inherited) to that path as
JSON at session end: ``.lefthook/scripts/stage_test_budget.py`` judges a stage's
changed tests against its fixed budget from it, so the two cannot time different
things.

Not enforced under ``--pdb``/``--trace`` (a person is stepping through it) or under
mutmut (``MUTANT_UNDER_TEST``), where the trampoline slows every call and a timing
failure would count as a killed mutant: a wrong oracle that reports green.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable, Generator, Iterable, Mapping
from pathlib import Path

import pytest

#: Seconds of call + function-scoped fixture setup, idle. See the module docstring.
CEILING_SECONDS = 5

#: Seconds of function-scoped fixture setup summed over one module's tests, idle.
MODULE_SETUP_BUDGET_SECONDS = 30.0

MARKER = "slow"
MARKER_HELP = (
    f"{MARKER}(reason=...): this test may exceed the {CEILING_SECONDS:g}s per-test "
    "ceiling (tests/slow_test_ceiling.py); the reason must say why"
)

_MUTMUT_ENV = "MUTANT_UNDER_TEST"
_CI_ENV = "CI"

#: The `user_properties` key a worker's report carries an over-ceiling message
#: under, so the controller can list it when the ceiling only reports.
_REPORTED = "slow_test_ceiling"

#: The `user_properties` key a report carries its function-scoped setup seconds
#: under, so the controller can sum a module's across workers.
_SETUP = "slow_test_ceiling_setup"

#: The `user_properties` key a report carries ``[seconds, exempt]`` under, when
#: ``$LOREGARDEN_TEST_SECONDS_FILE`` asks for the record.
_MEASURED = "slow_test_ceiling_measured"
_RECORD_ENV = "LOREGARDEN_TEST_SECONDS_FILE"

#: What a breach reruns on, matched by pytest-rerunfailures against
#: ``f"{type(exc).__name__}: {exc}"``.
_RERUN_ON = r"^SlowTestCeilingExceeded: "

#: Stack samples a breach carries: at the ceiling, then two more while still over.
SAMPLES = 3
#: Innermost frames kept per sample; the outer ones are pytest's own call chain.
SAMPLE_FRAMES = 10


class SlowTestCeilingExceeded(pytest.fail.Exception):
    """A test over the ceiling. A `pytest.fail` (printed as its message, no
    traceback into this plugin) with a name of its own, so the rerun matches it
    and nothing else."""

    def __init__(self, message: str) -> None:
        super().__init__(message, pytrace=False)


def load_factor(
    loadavg: Callable[[], tuple[float, float, float]] = os.getloadavg,
    cpu_count: Callable[[], int | None] = os.cpu_count,
) -> float:
    """How many runnable processes per core, floored at 1: the ceiling's multiplier."""
    cpus = cpu_count() or 1
    return max(1.0, loadavg()[0] / cpus)


def marker_error(item: pytest.Item) -> str | None:
    """Why this item's `slow` markers are invalid, if they are."""
    for mark in item.iter_markers(name=MARKER):
        reason = mark.kwargs.get("reason")
        if mark.args or set(mark.kwargs) - {"reason"}:
            return f"@pytest.mark.{MARKER} takes only reason=...: got {mark}"
        if (
            not isinstance(reason, str) or not reason.strip()
        ):  # py-org: allow-isinstance - a marker kwarg is an arbitrary user object
            return (
                f"@pytest.mark.{MARKER} needs a non-empty reason=... saying why this "
                "test cannot be faster"
            )
    return None


def module_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def over_budget_message(module: str, seconds: float, budget: float, factor: float) -> str:
    scaled = f" ({MODULE_SETUP_BUDGET_SECONDS:g}s x load factor {factor:.2f})" if factor > 1 else ""
    return (
        f"{module}: its tests spent {seconds:.2f}s in function-scoped fixture setup, over "
        f"the per-module budget of {budget:.2f}s{scaled}.\n"
        "A fixture rebuilt for every test is repeating work: build it once (module or "
        "session scope, or a template copied per test) and prove the tests cannot "
        "change what they share."
    )


def over_ceiling_message(nodeid: str, seconds: float, ceiling: float, factor: float) -> str:
    scaled = f" ({CEILING_SECONDS:g}s x load factor {factor:.2f})" if factor > 1 else ""
    return (
        f"{nodeid} took {seconds:.2f}s (call + function-scoped fixture setup), over the "
        f"per-test ceiling of {ceiling:.2f}s{scaled}.\n"
        'Make it faster, or mark it @pytest.mark.slow(reason="why it cannot be"). '
        "Do not add it to tests/slow_test_ratchet.py: that list only shrinks."
    )


class StackWatch:
    """One daemon thread that samples a test thread's stack once it runs over.

    Armed at the start of each test's call with the time it has left, disarmed
    at the end; it only wakes for a test that is still running at its deadline,
    so a test under the ceiling costs two condition-variable calls.
    """

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self._clock = clock
        self._cond = threading.Condition()
        self._target: int | None = None
        self._started = 0.0
        self._next = 0.0
        self._period = 0.0
        self._samples: list[str] = []
        self._thread: threading.Thread | None = None

    def arm(self, *, elapsed: float, deadline: float) -> None:
        """Watch the calling thread; `elapsed` already spent, first sample at `deadline`."""
        with self._cond:
            now = self._clock()
            self._target = threading.get_ident()
            self._started = now - elapsed
            self._next = now + max(0.0, deadline - elapsed)
            self._period = max(deadline / 2, 0.01)
            self._samples = []
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="slow-test-ceiling-watch", daemon=True
                )
                self._thread.start()
            self._cond.notify()

    def disarm(self) -> list[str]:
        """Stop watching; the samples taken while this test was over its deadline."""
        with self._cond:
            self._target = None
            samples, self._samples = self._samples, []
            return samples

    def _run(self) -> None:
        with self._cond:
            while True:
                if self._target is None or len(self._samples) >= SAMPLES:
                    self._cond.wait()
                    continue
                wait = self._next - self._clock()
                if wait > 0:
                    self._cond.wait(wait)
                    continue
                frame = sys._current_frames().get(self._target)
                if frame is not None:
                    elapsed = self._clock() - self._started
                    stack = "".join(traceback.format_stack(frame)[-SAMPLE_FRAMES:])
                    self._samples.append(f"  at {elapsed:.2f}s:\n{stack}")
                self._next += self._period


def with_samples(message: str, samples: list[str]) -> str:
    if not samples:
        return message
    return (
        f"{message}\nWhere it was while over the ceiling (the test thread's innermost "
        f"{SAMPLE_FRAMES} frames, sampled):\n" + "".join(samples)
    )


class SlowTestCeiling:
    """The pytest plugin. Registered by conftest.py's `pytest_configure`."""

    def __init__(
        self, inherited: Iterable[str], enforce: bool, fail: bool, worker: bool = False
    ) -> None:
        self._inherited = frozenset(inherited)
        self._enforce = enforce
        self._fail = fail
        #: An xdist worker: its reports reach the controller, which does the summing.
        self._worker = worker
        self._reported: list[str] = []
        #: Function-scoped setup per module, summed from the reports.
        self._module_setup: dict[str, float] = {}
        #: Modules over the budget, found at session end, for the summary.
        self._over_budget: list[str] = []
        #: Function-scoped setup, per test, from the call wrapper to the report.
        self._setup_seconds: dict[str, float] = {}
        self._fixture_seconds: dict[str, float] = {}
        #: Call + function-scoped setup, per test, from the call wrapper to the report.
        self._seconds: dict[str, float] = {}
        #: Stack samples taken while a test was over the ceiling, for its report.
        self._samples: dict[str, list[str]] = {}
        self._current: str | None = None
        #: Per fixture setup in progress, the seconds its nested setups took.
        self._nested: list[float] = []
        self._watch = StackWatch()
        #: Where the timed-seconds record goes, or None when nobody asked for one.
        self._record_path = os.environ.get(_RECORD_ENV) or None
        self._record: dict[str, dict[str, object]] = {}

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> Generator[None, None, None]:
        self._current = item.nodeid
        self._fixture_seconds[item.nodeid] = 0.0
        error = marker_error(item)
        if error is not None:
            pytest.fail(error, pytrace=False)
        yield

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef: pytest.FixtureDef) -> Generator[None, None, None]:
        """Time one fixture's own setup, less any fixture it requested from its body.

        `request.getfixturevalue` inside a function fixture sets the requested
        fixture up within this one's setup. A session-scoped build reached that
        way (`isolated_db` asks for the prod-shape template) is not the test's
        cost, so each fixture is charged only its exclusive time.
        """
        self._nested.append(0.0)
        started = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter() - started
            exclusive = elapsed - self._nested.pop()
            if self._nested:
                self._nested[-1] += elapsed
        if fixturedef.scope == "function" and self._current is not None:
            self._fixture_seconds[self._current] += exclusive

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, None, None]:
        applies = self._applies(item)
        if applies:
            self._watch.arm(
                elapsed=self._fixture_seconds.get(item.nodeid, 0.0),
                deadline=CEILING_SECONDS * load_factor(),
            )
        started = time.perf_counter()
        try:
            outcome = yield
        finally:
            samples = self._watch.disarm() if applies else []
        # Popped only now: a fixture the test requests mid-call
        # (request.getfixturevalue) still adds its setup time to this key.
        setup = self._fixture_seconds.pop(item.nodeid, 0.0)
        seconds = setup + time.perf_counter() - started
        self._seconds[item.nodeid] = seconds
        if applies:
            self._setup_seconds[item.nodeid] = setup
        self._samples[item.nodeid] = samples
        if not self._fail or outcome.excinfo is not None or not applies:
            return
        factor = load_factor()
        ceiling = CEILING_SECONDS * factor
        if seconds > ceiling:
            message = over_ceiling_message(item.nodeid, seconds, ceiling, factor)
            outcome.force_exception(SlowTestCeilingExceeded(with_samples(message, samples)))

    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        """In CI, give every item one warm rerun for a breach and nothing else.
        A test with a `flaky` marker of its own keeps it as written."""
        if not self._fail:
            return
        for item in items:
            if item.get_closest_marker("flaky") is None:
                item.add_marker(pytest.mark.flaky(reruns=1, only_rerun=[_RERUN_ON]))

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo
    ) -> Generator[None, None, None]:
        outcome = yield
        if call.when != "call":
            return
        self._current = None
        report = outcome.get_result()
        seconds = self._seconds.pop(item.nodeid, 0.0)
        samples = self._samples.pop(item.nodeid, [])
        setup = self._setup_seconds.pop(item.nodeid, None)
        if setup is not None:
            report.user_properties.append((_SETUP, setup))
        if self._record_path is not None:
            report.user_properties.append((_MEASURED, [seconds, not self._applies(item)]))
        # In CI the call wrapper already failed it; here only the local report.
        if self._fail or not report.passed or not self._applies(item):
            return
        factor = load_factor()
        ceiling = CEILING_SECONDS * factor
        if seconds > ceiling:
            message = over_ceiling_message(item.nodeid, seconds, ceiling, factor)
            report.user_properties.append((_REPORTED, with_samples(message, samples)))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """Collect reported (not failed) overruns, from this process or an xdist worker,
        and sum each module's function-scoped setup. A call a rerun replaces is not
        counted: its replacement carries the setup again."""
        self._reported.extend(value for key, value in report.user_properties if key == _REPORTED)
        if self._worker or report.outcome == "rerun":
            return
        for key, value in report.user_properties:
            if key == _MEASURED:
                self._record[report.nodeid] = {"seconds": value[0], "exempt": value[1]}
            if key == _SETUP:
                module = module_of(report.nodeid)
                self._module_setup[module] = self._module_setup.get(module, 0.0) + value

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """Name every module over the setup budget; in CI, fail the run for it."""
        if self._record_path is not None and not self._worker:
            Path(self._record_path).write_text(json.dumps(self._record), encoding="utf-8")
        if self._worker or not self._enforce or _MUTMUT_ENV in os.environ:
            return
        factor = load_factor()
        budget = MODULE_SETUP_BUDGET_SECONDS * factor
        self._over_budget = [
            over_budget_message(module, seconds, budget, factor)
            for module, seconds in sorted(self._module_setup.items())
            if seconds > budget
        ]
        if self._over_budget and self._fail and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter) -> None:
        if self._reported:
            terminalreporter.section("tests over the per-test ceiling (reported; CI fails these)")
            for message in self._reported:
                terminalreporter.write_line(message.splitlines()[0])
        if self._over_budget:
            verdict = "these fail the run" if self._fail else "reported; CI fails these"
            terminalreporter.section(f"modules over the per-module setup budget ({verdict})")
            for message in self._over_budget:
                terminalreporter.write_line(message)

    def _applies(self, item: pytest.Item) -> bool:
        if not self._enforce or _MUTMUT_ENV in os.environ:
            return False
        if item.get_closest_marker(MARKER) is not None:
            return False
        return item.nodeid not in self._inherited


def register(
    config: pytest.Config, inherited: Iterable[str], environ: Mapping[str, str] | None = None
) -> None:
    """Declare the marker and install the plugin on this run."""
    env = os.environ if environ is None else environ
    config.addinivalue_line("markers", MARKER_HELP)
    stepping = bool(config.getoption("usepdb", False) or config.getoption("trace", False))
    fail = env.get(_CI_ENV) == "true"
    if fail and not config.pluginmanager.hasplugin("rerunfailures"):
        # Without the rerun, one noisy run of one test fails the build.
        raise pytest.UsageError(
            "the per-test ceiling fails tests in CI only through one warm rerun, and "
            "pytest-rerunfailures is not installed (or was disabled with -p no:rerunfailures)"
        )
    worker = hasattr(config, "workerinput")
    config.pluginmanager.register(
        SlowTestCeiling(inherited, enforce=not stepping, fail=fail, worker=worker),
        "slow_test_ceiling",
    )
