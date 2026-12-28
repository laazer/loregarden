"""A stalled runner is named as one event, not as N independent slow tests.

A stalled xdist worker fails **whatever test it happened to be holding**, so the
per-test ceiling turns one machine-level event into a stream of unrelated-looking
timeouts — and each one gets fixed as if it were that test's own slowness. On
2026-11-23 all four CI workers stalled at once and the four tests they held
failed together at 182-187 s, past the tighter ceiling in force then; one of
those four was then fixed structurally, on its own (lg-carry-product-831),
because nothing in the run said the four were one thing.

This writes a pytest terminal section that says it. The verdict line rewrites the
count — "one stalled runner, not 4 independent slow tests" — because every other
line in a pytest summary names a symptom and this one names the event.

**What it cannot see.** A stall that held exactly *one* test is not
distinguishable from a genuinely slow test by anything inside a run, and the
non-cluster verdict says so in the run's own output rather than leaving the next
reader to re-propose the check that was already rejected: a CPU-versus-wall-clock
discriminator separates nothing here, because this suite's slow tests are
subprocess waits, socket reads and lock acquisitions, all low-CPU.

**It never changes an outcome.** Not the run's exit code, not any test's result.
A false positive costs a sentence; converting a real four-way hang to green would
be the one outcome worse than the defect this fixes
(design af687786-6832-4e45-a12f-c2a8e2a0cafa, D10).

**It prints only when it has something to say,** and only once: the controller
writes the section (`hasattr(config, "workerinput")` is false), so a run under
`-n 10` prints it once rather than ten times, and a run with no timeout failures
prints nothing at all — thousands of green runs would otherwise each pay a line
for one stalled run that is already loud, because tests failed.

Registered from `tests/conftest.py`; the copy, the thresholds and the five states
are design artifact af687786-6832-4e45-a12f-c2a8e2a0cafa (D1-D11), and
`tests/test_stall_report.py` pins every sentence of it.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import pytest

#: Seconds, the widest spread a cluster of timeout failures may have.
#:
#: The clustering signal is the RESUME instant, not the start instant: a frozen
#: runner's held tests all report when it comes back, which is why the
#: 2026-11-23 four fired 62-67 s PAST the ceiling in force then, and within 5 s
#: of each other. 30 s is six times that observed spread and still a tenth of the
#: ceiling, so two genuinely slow tests happening to fail inside the same
#: half-minute of a ~45-minute run stays rare. A window set at the measurement
#: (5 s) fits one observation and leaves no room for the next stall to be
#: slightly worse; a window a full ceiling wide makes most pairs a "stall".
CLUSTER_WINDOW_SECONDS = 30.0

#: Failures, and distinct workers, a cluster needs. Two is the smallest number
#: that can be a cluster at all, and the distinct-worker requirement is what
#: carries the meaning: one worker failing twice in a row is that worker's tests.
#: A 3-failure rule would be unreachable on the 2 workers this machine routinely
#: grants ($LOREGARDEN_CAPACITY_WORKERS), and a verdict that cannot fire locally
#: reads as "no stall" rather than "cannot tell".
CLUSTER_MIN_FAILURES = 2
CLUSTER_MIN_WORKERS = 2

#: Failure lines listed before the rest become a count. The verdict is the point
#: and a long list buries it; twelve clears the largest realistic cluster (one
#: in-flight test per worker: 10 here under `-n auto`, 4 per CI shard), so the
#: cap fires only on a persistently-stalling shard, where the count matters and
#: the individual nodeids do not.
MAX_LISTED_FAILURES = 12

#: The fixed leading string every header begins with, in all four cases. It is
#: the operator's and an agent's access path into a long hook log
#: (`grep -n 'timeout failures:'`) and must not drift between cases.
SECTION_HEADER_PREFIX = "timeout failures:"

#: The one place the ceiling is set, quoted bare and pasteable in the verdict.
CEILING_AUTHORITY = "server/pyproject.toml [tool.pytest.ini_options] timeout"

#: pytest-timeout's own words, and they must be how the failure ENDS rather
#: than something it quotes. A timeout failure is identified by the plugin's
#: message, never inferred from duration: duration would also catch
#: `tests/slow_test_ceiling.py`'s 5 s ratchet, which answers a different
#: question ("is this test too slow for this suite", not "was this runner
#: stalled"). The first alternative is the wording this venv's pytest-timeout
#: 2.3 actually produces, captured from a real run; the second is the older
#: spelling, kept so a version bump does not silently retire the detector.
#:
#: The tail anchor is not tidiness. A test in THIS suite runs a nested pytest
#: and asserts over its stdout, so its own assertion failure embeds
#: "Failed: Timeout (>3.0s) from pytest-timeout." verbatim — and a detector
#: searching anywhere inside the text recorded those innocent tests in the outer
#: run's own verdict section, at "38.5s master". A failure IS a timeout when
#: that is its last word; a failure that merely contains the sentence is
#: reporting on someone else's timeout.
_TIMEOUT_MESSAGE_RE = re.compile(
    r"(?:Timeout\s*\(>\s*[\d.]+\s*s\)\s*from pytest-timeout"
    r"|Failed:\s*Timeout\s*>\s*[\d.]+\s*s)\.?\s*$"
)

#: The `user_properties` key a worker's report carries its timeout under, so the
#: controller can cluster failures it did not see fire. The same seam
#: `tests/slow_test_ceiling.py` uses to carry a worker's measurement home.
_FAILURE = "stall_report"


def is_timeout_failure(longrepr: object) -> bool:
    """Whether ``longrepr`` is pytest-timeout saying THIS test's timer fired."""
    return bool(_TIMEOUT_MESSAGE_RE.search(_crash_message(longrepr)))


def _crash_message(longrepr: object) -> str:
    """The failure's own crash line, or the whole text when it has no structure.

    pytest hands a report's `longrepr` with a `reprcrash` whose `message` is the
    one line the failure came down to; a plain string (what the unit tests pass)
    has none. Reading the crash line rather than the traceback is the other half
    of the tail anchor above: the text a nested run's stdout was asserted over
    sits in the traceback, never in the crash line.
    """
    crash = getattr(longrepr, "reprcrash", None)
    return str(longrepr) if crash is None else str(crash.message)


@dataclass(frozen=True)
class TimeoutFailure:
    """One test that failed on time, and when it fired.

    ``seconds`` is the fire instant — seconds into the run, not the test's own
    duration. That is the quantity the verdict clusters on, because a stalled
    runner's held tests all report when it comes back.
    """

    nodeid: str
    worker: str
    seconds: float


@dataclass(frozen=True)
class Verdict:
    """What the run's timeout failures were, as a terminal section."""

    #: `cluster`, `not_a_cluster` or `could_not_classify`.
    state: str
    header: str
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join([self.header, *self.lines])


def _listed(failures: list[TimeoutFailure]) -> list[str]:
    """At most ``MAX_LISTED_FAILURES`` lines, then the remainder as a count.

    The counts in the verdict's own sentences are always the true totals and are
    never truncated with this list: "12 tests failed on time" on a 400-failure
    shard is a wrong number, which is worse than a short list (D11).
    """
    lines = [f"  {f.seconds:.1f}s  {f.worker}  {f.nodeid}" for f in failures[:MAX_LISTED_FAILURES]]
    remainder = len(failures) - MAX_LISTED_FAILURES
    if remainder > 0:
        lines.append(f"… and {remainder} more on the same workers")
    return lines


def _distinct_workers(failures: list[TimeoutFailure]) -> list[str]:
    """Each distinct worker once, `gw0, gw1, gw2` order rather than `gw0, gw10, gw2`.

    Sorted rather than collected into a set or left in arrival order: reports
    reach the controller out of order and two workers that resumed together are
    timed microseconds apart, so an operator comparing two logs of the same run
    would read a difference that is not there.
    """

    def natural(worker: str) -> tuple[str, int, str]:
        digits = re.search(r"(\d+)$", worker)
        prefix = worker[: digits.start()] if digits else worker
        return (prefix, int(digits.group(1)) if digits else -1, worker)

    return sorted({failure.worker for failure in failures}, key=natural)


def _stopped_early_line() -> str:
    """What is true of a run that stopped at the first failure.

    Measured at this commit rather than assumed (design D6 made its own wording
    conditional on the check): under `-n 2 -x`, pytest-xdist 3.6 reports EVERY
    in-flight failure before `dsession.Interrupted` stops the run, so the sibling
    workers are not cut off before they can report and a local run does see a
    cluster. What is still true is narrower, and is all this says.
    """
    return (
        "This run stopped at the first failure (-x), so tests the other workers had not yet "
        "reached could never fail — a wider stall can read as a narrower one here. "
        "CI runs without it and sees the whole run."
    )


def _cluster(failures: list[TimeoutFailure], ceiling: float, total: int) -> Verdict:
    count = len(failures)
    workers = _distinct_workers(failures)
    span = failures[-1].seconds - failures[0].seconds
    return Verdict(
        state="cluster",
        header=f"{SECTION_HEADER_PREFIX} one stalled runner, not {count} independent slow tests",
        lines=[
            f"{count} tests failed on time within {span:.1f}s of each other, on "
            f"{len(workers)} of {total} workers ({', '.join(workers)}).",
            f"A stalled runner fails whatever test it was holding, so these {count} are one "
            f"event, not {count} slow tests — fix the stall, not the tests.",
            *_listed(failures),
            f"The ceiling they hit is {ceiling:.0f}s, set in {CEILING_AUTHORITY}, which is the "
            "one place it is set.",
        ],
    )


def _not_a_cluster(failures: list[TimeoutFailure], ceiling: float) -> Verdict:
    del ceiling  # the single authority is named by the cluster and error cases
    header = f"{SECTION_HEADER_PREFIX} not a stalled runner"
    if len(failures) == 1:
        only = failures[0]
        return Verdict(
            state="not_a_cluster",
            header=header,
            lines=[
                f"1 test failed on time, at {only.seconds:.1f}s on {only.worker}: {only.nodeid}",
                "A stall that held exactly one test cannot be told apart from a test that was "
                "genuinely slow — nothing inside a run distinguishes them. A "
                "CPU-versus-wall-clock check was tried and rejected: this suite's slow tests "
                "are subprocess waits, socket reads and lock acquisitions, all low-CPU, so CPU "
                "time separates nothing here.",
                "Read it as the test's own time unless you saw the machine stall.",
            ],
        )
    workers = _distinct_workers(failures)
    span = failures[-1].seconds - failures[0].seconds
    return Verdict(
        state="not_a_cluster",
        header=header,
        lines=[
            f"{len(failures)} tests failed on time, spread over {span:.0f}s on "
            f"{len(workers)} worker(s) — not clustered, so not read as a stalled runner.",
            *_listed(failures),
            f"A cluster is {CLUSTER_MIN_FAILURES} or more failures inside "
            f"{CLUSTER_WINDOW_SECONDS:.0f}s on {CLUSTER_MIN_WORKERS} or more distinct workers. "
            "One worker failing twice is that worker's tests, not a stalled runner.",
        ],
    )


def _could_not_classify(reason: str, ceiling: float) -> Verdict:
    """D9: the detector failing to classify is reported, never swallowed.

    The whole sentence is the header, because this state is one printed line
    naming itself — and because a resolver that fell back to "not a stalled
    runner" would report the absence of a verdict as a verdict, which is the
    defect's own shape.
    """
    return Verdict(
        state="could_not_classify",
        header=(
            f"{SECTION_HEADER_PREFIX} could not classify — {reason}. The failures are listed "
            f"above with their own tracebacks; the ceiling they hit is {ceiling:.0f}s, set in "
            f"{CEILING_AUTHORITY}."
        ),
    )


def verdict(
    failures: list[TimeoutFailure],
    *,
    ceiling_seconds: float,
    total_workers: int,
    stopped_early: bool = False,
    unclassifiable: str = "",
) -> Verdict | None:
    """The run's verdict on its timeout failures, or None when it has nothing to say.

    ``None`` rather than an empty-bodied verdict for a run with no timeout
    failures: a header-bearing object is how "nothing is printed" (D8) becomes a
    line on thousands of green runs.
    """
    if not failures:
        return None
    ordered = sorted(failures, key=lambda f: (f.seconds, f.worker, f.nodeid))
    if unclassifiable:
        # Before classifying, not after: a verdict that classified first and
        # mentioned the problem afterwards would state a conclusion it has no
        # evidence for, which is worse than saying it could not tell.
        decided = _could_not_classify(unclassifiable, ceiling_seconds)
    elif (
        len(ordered) >= CLUSTER_MIN_FAILURES
        and len(_distinct_workers(ordered)) >= CLUSTER_MIN_WORKERS
        # Measured first to last, not between neighbours: the window bounds the
        # event, so a slow drift of 10 failures 9 s apart is not one.
        and ordered[-1].seconds - ordered[0].seconds <= CLUSTER_WINDOW_SECONDS
    ):
        decided = _cluster(ordered, ceiling_seconds, total_workers)
    else:
        decided = _not_a_cluster(ordered, ceiling_seconds)
    if not stopped_early:
        return decided
    # The caveat annotates; it never downgrades a verdict that was reached.
    return Verdict(
        state=decided.state,
        header=decided.header,
        lines=[*decided.lines, _stopped_early_line()],
    )


class StallReport:
    """Collects this run's timeout failures and writes the verdict once.

    Workers collect and carry; the controller clusters and prints. A worker that
    printed would print one copy per worker.
    """

    def __init__(self, *, ceiling_seconds: float, worker_id: str, worker: bool) -> None:
        self._ceiling = ceiling_seconds
        self._worker_id = worker_id
        self._worker = worker
        self._failures: list[TimeoutFailure] = []
        self._seen: set[str] = set()
        self._workers: set[str] = set()
        self._started: float | None = None
        self._stopped_early = False
        self._unclassifiable = ""

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        del session
        # Wall clock rather than a monotonic clock on purpose: under xdist a
        # worker's report is timed in its own process, and only an absolute
        # instant is comparable across them.
        self._started = time.time()

    def pytest_configure_node(self, node) -> None:
        """xdist, on the controller, once per worker: how many workers ran."""
        self._workers.add(node.gateway.id)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        """Any phase, not just the call.

        `timeout_func_only` is unset in `server/pyproject.toml`, so pytest-timeout
        arms its timer over the whole runtest protocol and a stalled machine
        freezes the worker wherever it happened to be — in this suite as often
        inside a fixture as inside a test body, since the hangs its own comment
        names (subprocess waits, socket reads, lock acquisitions) are mostly
        fixture work. The phase a runner froze in is no part of "was this runner
        stalled", and a verdict that counted only the call phase printed no
        section at all on a four-worker stall held in setup.
        """
        outcome = yield
        report = outcome.get_result()
        if not report.failed or not is_timeout_failure(report.longrepr):
            return
        # Carried on the report so the controller sees a failure that fired in
        # another process, with the worker id only that process knows. One list
        # backs all three phases of an item, so a setup timeout rides along on
        # the teardown report too — the controller dedupes by nodeid.
        report.user_properties.append((_FAILURE, (report.nodeid, self._worker_id, report.stop)))
        del item, call

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if self._worker:
            return
        for key, value in report.user_properties:
            if key != _FAILURE:
                continue
            nodeid, worker, stop = value
            if not worker:
                self._unclassifiable = "a report reached the controller with no worker id"
                continue
            # One test is one held test however many phases its timer fired in:
            # a test that times out in setup and again in teardown would
            # otherwise count twice towards CLUSTER_MIN_FAILURES and be listed
            # twice, which inflates the one number the verdict exists to state.
            if nodeid in self._seen:
                continue
            self._seen.add(nodeid)
            started = self._started if self._started is not None else stop
            self._failures.append(
                TimeoutFailure(nodeid=nodeid, worker=worker, seconds=max(0.0, stop - started))
            )

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if self._worker:
            return
        maxfail = session.config.getoption("maxfail", 0) or 0
        self._stopped_early = bool(session.shouldstop) or (
            maxfail > 0 and session.testsfailed >= maxfail
        )

    def pytest_terminal_summary(self, terminalreporter) -> None:
        if self._worker:
            return
        decided = verdict(
            self._failures,
            ceiling_seconds=self._ceiling,
            total_workers=max(len(self._workers), len(_distinct_workers(self._failures)), 1),
            stopped_early=self._stopped_early,
            unclassifiable=self._unclassifiable,
        )
        if decided is None:
            return
        terminalreporter.section(decided.header)
        for line in decided.lines:
            terminalreporter.write_line(line)


def _ceiling_of(config: pytest.Config) -> float:
    """The ceiling this run is using, from the flag or the ini.

    Zero when pytest-timeout is not installed at all: there is then no ceiling
    for a timeout failure to have hit, and no failure for this plugin to see
    either, so the number is never printed.
    """
    try:
        ini = config.getini("timeout")
    except ValueError:  # silent-ok: no pytest-timeout, so no ini key and no timeout failures
        ini = None
    return float(config.getoption("timeout", None) or ini or 0)


def register(config: pytest.Config) -> None:
    """Install the verdict on this run. Reads the ceiling the run is using."""
    worker = hasattr(config, "workerinput")
    worker_id = config.workerinput["workerid"] if worker else "master"
    config.pluginmanager.register(
        StallReport(ceiling_seconds=_ceiling_of(config), worker_id=worker_id, worker=worker),
        "stall_report",
    )
