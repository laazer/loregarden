"""The stall verdict: one stalled runner named as one event, not N slow tests.

The defect this covers (lg-carry-product-3289) is that a stalled xdist worker
fails whatever test it was holding, so a run reports N unrelated-looking
timeouts and each gets fixed as if it were that test's own slowness. The fix is
a verdict in the run's own output. These tests pin it.

Two halves, deliberately:

* the pure function (`stall_report.verdict`), which needs no pytest run, so
  every threshold, every state and every verbatim sentence of design artifact
  af687786-6832-4e45-a12f-c2a8e2a0cafa (D1-D11) is asserted cheaply; and
* one synthesised run (R6), a real nested pytest under `-n 2` with real
  pytest-timeout failures, because the wiring - worker to controller, printed
  once, printed by the controller only - is the part a unit test cannot see.
  AC4 asks for a synthesised run by name: nobody can produce a real stall on
  demand.

**Verbatim copy is asserted on purpose.** AC7 names the copy as the deliverable.
A verdict that says the right shape in its own words is a different verdict: the
sentences are what tell the operator the symptoms are one event, and they were
chosen against a measurement (D2's real-data read). So these tests compare
sentences, not keywords.

**The one place these tests depart from the design artifact** is D6's
truncated-run sentence. D6 made its own wording conditional on a check ("if step
5 finds -x does NOT suppress the sibling reports, this line is dropped and the
finding is recorded instead - the decision is 'say it where it is true'"). The
check was run at this commit, with pytest-xdist 3.6 and pytest-timeout 2.3 from
this venv: four 8-second tests under `-n 2 -x --timeout 3` reported BOTH
in-flight failures, `test_a` on gw0 and `test_c` on gw1, before
`xdist.dsession.Interrupted` stopped the run. So `-x` does not suppress the
sibling workers' reports and a local run does see a cluster. The sentence
therefore may not claim the siblings were cut off before reporting; what is
still true under `-x` is narrower, and that is what
`test_a_stopped_run_says_only_what_is_true_of_it` pins.
`test_dash_x_does_not_suppress_the_sibling_workers_reports` keeps the
measurement itself runnable, so the day xdist changes this the claim fails
rather than quietly becoming wrong again.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tests.stall_report import (
    CLUSTER_MIN_FAILURES,
    CLUSTER_MIN_WORKERS,
    CLUSTER_WINDOW_SECONDS,
    MAX_LISTED_FAILURES,
    SECTION_HEADER_PREFIX,
    TimeoutFailure,
    is_timeout_failure,
    verdict,
)

#: The ceiling the verdict quotes. Passed in rather than read, so these tests do
#: not move when the ini does - the ini's value is AC8's question, not this
#: module's.
CEILING = 300.0

#: pytest-timeout's own words, captured from the real nested run below at this
#: commit. The detector keys on this text, so a test that invented the string
#: would prove only that the invention round-trips.
REAL_TIMEOUT_LONGREPR = "Failed: Timeout (>3.0s) from pytest-timeout."


def _failure(nodeid: str, worker: str, seconds: float) -> TimeoutFailure:
    return TimeoutFailure(nodeid=nodeid, worker=worker, seconds=seconds)


def _stall(count: int = 4, *, start: float = 182.0, step: float = 1.5) -> list[TimeoutFailure]:
    """The 2026-11-23 shape: one test per worker, all firing within a few seconds.

    Built by a helper rather than in each test body, so a broken builder is one
    visible failure instead of N tests that each quietly assert something else.
    """
    return [
        _failure(f"tests/test_{chr(ord('a') + i)}.py::test_it", f"gw{i}", start + i * step)
        for i in range(count)
    ]


# --------------------------------------------------------------------------
# AC4/AC7, D4 - the cluster verdict
# --------------------------------------------------------------------------


def test_a_cluster_is_named_as_one_stalled_runner_not_n_slow_tests():
    """D4. The header carries the whole answer, because a long hook log is skimmed."""
    result = verdict(_stall(), ceiling_seconds=CEILING, total_workers=4)

    assert result is not None
    assert result.state == "cluster"
    assert result.header == "timeout failures: one stalled runner, not 4 independent slow tests"


def test_the_cluster_verdict_states_the_span_the_workers_and_the_instruction():
    """D4's body, verbatim. The second sentence is the ticket's own defect written
    as instruction: each of these was being fixed as if it were its own slowness."""
    result = verdict(_stall(), ceiling_seconds=CEILING, total_workers=4)

    assert (
        "4 tests failed on time within 4.5s of each other, on 4 of 4 workers "
        "(gw0, gw1, gw2, gw3)." in result.text
    )
    assert (
        "A stalled runner fails whatever test it was holding, so these 4 are one event, "
        "not 4 slow tests — fix the stall, not the tests." in result.text
    )


def test_the_cluster_verdict_names_the_one_place_the_ceiling_is_set():
    """D2/D4: the path is bare and pasteable, and naming it is AC2's single
    authority reaching the person who just hit it."""
    result = verdict(_stall(), ceiling_seconds=CEILING, total_workers=4)

    assert (
        "The ceiling they hit is 300s, set in server/pyproject.toml "
        "[tool.pytest.ini_options] timeout, which is the one place it is set." in result.text
    )


def test_each_failure_is_listed_once_with_its_fire_instant_worker_and_nodeid():
    result = verdict(_stall(), ceiling_seconds=CEILING, total_workers=4)

    assert "  182.0s  gw0  tests/test_a.py::test_it" in result.lines
    assert "  186.5s  gw3  tests/test_d.py::test_it" in result.lines


def test_the_failures_are_listed_fire_instant_ascending_not_in_arrival_order():
    """D3: the cluster must be visible as adjacency, not claimed in prose. A
    verdict that printed them in the order the controller happened to receive
    them would pass every assertion above - reports arrive out of order under
    xdist, which is the whole reason this is stated as a decision."""
    shuffled = [
        _failure("tests/test_d.py::test_it", "gw3", 186.5),
        _failure("tests/test_a.py::test_it", "gw0", 182.0),
        _failure("tests/test_c.py::test_it", "gw2", 185.0),
        _failure("tests/test_b.py::test_it", "gw1", 183.5),
    ]

    listed = [
        line
        for line in verdict(shuffled, ceiling_seconds=CEILING, total_workers=4).lines
        if re.match(r"^ {2}\d", line)
    ]

    assert [line.split()[1] for line in listed] == ["gw0", "gw1", "gw2", "gw3"]


# --------------------------------------------------------------------------
# AC1/AC7, D5 - the non-cluster verdict, where AC1's second branch is met
# --------------------------------------------------------------------------


def test_one_timeout_failure_is_not_read_as_a_stalled_runner():
    result = verdict(
        [_failure("tests/test_a.py::test_it", "gw0", 301.2)],
        ceiling_seconds=CEILING,
        total_workers=4,
    )

    assert result.state == "not_a_cluster"
    assert result.header == "timeout failures: not a stalled runner"
    assert "1 test failed on time, at 301.2s on gw0: tests/test_a.py::test_it" in result.text


def test_the_one_failure_case_states_the_limit_and_what_was_tried():
    """AC1's second branch, in the run's own output rather than only in a comment.
    This sentence IS the ticket's answer for the case it cannot detect, so it is
    asserted whole: a verdict that merely said "cannot tell" would leave the next
    reader to re-propose the CPU check this ticket already rejected."""
    result = verdict(
        [_failure("tests/test_a.py::test_it", "gw0", 301.2)],
        ceiling_seconds=CEILING,
        total_workers=4,
    )

    assert (
        "A stall that held exactly one test cannot be told apart from a test that was "
        "genuinely slow — nothing inside a run distinguishes them. A CPU-versus-wall-clock "
        "check was tried and rejected: this suite's slow tests are subprocess waits, socket "
        "reads and lock acquisitions, all low-CPU, so CPU time separates nothing here."
        in result.text
    )
    assert "Read it as the test's own time unless you saw the machine stall." in result.text


def test_two_failures_far_apart_are_not_a_cluster():
    spread = [
        _failure("tests/test_a.py::test_it", "gw0", 300.0),
        _failure("tests/test_b.py::test_it", "gw1", 900.0),
    ]

    result = verdict(spread, ceiling_seconds=CEILING, total_workers=2)

    assert result.state == "not_a_cluster"
    assert (
        "2 tests failed on time, spread over 600s on 2 worker(s) — not clustered, so not "
        "read as a stalled runner." in result.text
    )


def test_two_failures_inside_the_window_on_ONE_worker_are_that_workers_tests():
    """D7: the distinct-worker requirement is what carries the meaning. A verdict
    that counted failures only would call this a stall, which is the loudest
    false positive available - one worker running two slow tests back to back."""
    same_worker = [
        _failure("tests/test_a.py::test_it", "gw0", 300.0),
        _failure("tests/test_b.py::test_it", "gw0", 305.0),
    ]

    result = verdict(same_worker, ceiling_seconds=CEILING, total_workers=4)

    assert result.state == "not_a_cluster"
    assert "One worker failing twice is that worker's tests, not a stalled runner." in result.text


def test_the_non_cluster_verdict_states_the_rule_it_applied():
    """D5: the non-cluster header must be as explicit as the cluster one, or
    absence of a verdict reads as a verdict - and the rule must be stated in the
    output, so the operator can see why their two failures did not qualify."""
    result = verdict(
        [
            _failure("tests/test_a.py::test_it", "gw0", 300.0),
            _failure("tests/test_b.py::test_it", "gw0", 305.0),
        ],
        ceiling_seconds=CEILING,
        total_workers=4,
    )

    assert (
        f"A cluster is {CLUSTER_MIN_FAILURES} or more failures inside "
        f"{CLUSTER_WINDOW_SECONDS:.0f}s on {CLUSTER_MIN_WORKERS} or more distinct workers."
        in result.text
    )


# --------------------------------------------------------------------------
# AC7, D7 - the three thresholds, at their boundaries
# --------------------------------------------------------------------------


def test_the_three_thresholds_are_the_decided_numbers():
    """D7. Pinned because each was decided against a measurement and a reader of
    the constant is meant to hold the reasoning, not the number: 30 s is six
    times the observed 5 s spread of the 2026-11-23 stall and a tenth of the
    ceiling; 2-on-2 is reachable on the 2 workers this machine routinely grants;
    12 clears the largest realistic cluster (10 workers here, 4 per CI shard)."""
    assert CLUSTER_WINDOW_SECONDS == 30
    assert CLUSTER_MIN_FAILURES == 2
    assert CLUSTER_MIN_WORKERS == 2
    assert MAX_LISTED_FAILURES == 12


@pytest.mark.parametrize(
    ("span", "state"),
    [
        (CLUSTER_WINDOW_SECONDS - 0.1, "cluster"),
        (CLUSTER_WINDOW_SECONDS, "cluster"),
        (CLUSTER_WINDOW_SECONDS + 0.1, "not_a_cluster"),
    ],
)
def test_the_window_is_inclusive_at_its_own_value(span: float, state: str):
    """Off-by-one on the boundary: `span < WINDOW` and `span <= WINDOW` both pass
    every other test here. The window is a ceiling on the spread, so a spread of
    exactly 30s is still one event."""
    pair = [
        _failure("tests/test_a.py::test_it", "gw0", 300.0),
        _failure("tests/test_b.py::test_it", "gw1", 300.0 + span),
    ]

    assert verdict(pair, ceiling_seconds=CEILING, total_workers=2).state == state


def test_the_span_is_measured_across_the_whole_cluster_not_between_neighbours():
    """A verdict that compared each failure with the previous one would call a
    slow drift of 10 failures 9s apart (81s end to end) a cluster. The window is
    a bound on the event, so it is measured first to last."""
    drift = [
        _failure(f"tests/test_{i}.py::test_it", f"gw{i % 2}", 300.0 + i * 9.0) for i in range(10)
    ]

    assert verdict(drift, ceiling_seconds=CEILING, total_workers=2).state == "not_a_cluster"


def test_three_workers_of_ten_still_cluster():
    """CLUSTER_MIN_WORKERS is a floor, not an equality with the worker count: a
    stall that froze 3 of 10 workers is still a stall, and `w == total` would
    pass every four-of-four test above."""
    result = verdict(_stall(3), ceiling_seconds=CEILING, total_workers=10)

    assert result.state == "cluster"
    assert "on 3 of 10 workers (gw0, gw1, gw2)." in result.text


# --------------------------------------------------------------------------
# AC7, D11 - truncation, with TRUE counts
# --------------------------------------------------------------------------


def test_a_long_cluster_lists_twelve_then_counts_the_remainder():
    result = verdict(_stall(20, step=0.5), ceiling_seconds=CEILING, total_workers=20)

    listed = [line for line in result.lines if re.match(r"^ {2}\d", line)]
    assert len(listed) == MAX_LISTED_FAILURES
    assert "… and 8 more on the same workers" in result.text


def test_a_truncated_list_never_truncates_the_counts():
    """D11, the mutation that matters: a verdict built from the LISTED failures
    rather than all of them says "12 tests failed on time" on a 20-failure run.
    A wrong number is worse than a short list, so the counts are the true totals."""
    result = verdict(_stall(20, step=0.5), ceiling_seconds=CEILING, total_workers=20)

    assert result.header == "timeout failures: one stalled runner, not 20 independent slow tests"
    assert "20 tests failed on time within" in result.text
    assert "on 20 of 20 workers" in result.text
    assert "12 tests failed on time" not in result.text


def test_a_cluster_at_the_cap_prints_no_remainder_line():
    """Off-by-one at the cap: `>= MAX` instead of `> MAX` appends "… and 0 more"."""
    result = verdict(
        _stall(MAX_LISTED_FAILURES, step=0.5),
        ceiling_seconds=CEILING,
        total_workers=MAX_LISTED_FAILURES,
    )

    assert len([line for line in result.lines if re.match(r"^ {2}\d", line)]) == 12
    assert "more on the same workers" not in result.text


# --------------------------------------------------------------------------
# AC7, D8/D9 - the states: nothing printed, and could-not-classify
# --------------------------------------------------------------------------


def test_a_run_with_no_timeout_failures_produces_no_section_at_all():
    """D8 empty, verbatim as a decision: no header, and no "no stalled runners
    detected" reassurance line. Returning an empty-bodied verdict instead would
    still print a header on every one of thousands of green runs."""
    assert verdict([], ceiling_seconds=CEILING, total_workers=4) is None


def test_a_verdict_that_cannot_be_reached_says_so_rather_than_guessing():
    """D9. The detector failing to classify is reported in the section, never
    swallowed: a resolver that fell back to "not a stalled runner" would report
    the absence of a verdict as a verdict, which is the defect's own shape."""
    result = verdict(
        _stall(2),
        ceiling_seconds=CEILING,
        total_workers=4,
        unclassifiable="two reports reached the controller with no worker id",
    )

    assert result.state == "could_not_classify"
    assert result.header.startswith(SECTION_HEADER_PREFIX)
    assert (
        "timeout failures: could not classify — two reports reached the controller with no "
        "worker id. The failures are listed above with their own tracebacks; the ceiling "
        "they hit is 300s, set in server/pyproject.toml [tool.pytest.ini_options] timeout."
        in result.text
    )


def test_could_not_classify_wins_over_a_clusterable_shape():
    """The failures passed above WOULD cluster. A verdict that classified first
    and only mentioned the problem afterwards would state a conclusion it has no
    evidence for, which is worse than saying it could not tell."""
    result = verdict(
        _stall(4),
        ceiling_seconds=CEILING,
        total_workers=4,
        unclassifiable="the run was interrupted before the workers reported",
    )

    assert result.state == "could_not_classify"
    assert "one stalled runner" not in result.text


@pytest.mark.parametrize(
    "case",
    [
        "cluster",
        "not_a_cluster_one",
        "not_a_cluster_spread",
        "could_not_classify",
    ],
)
def test_every_header_begins_with_the_greppable_fixed_string(case: str):
    """D8 keyboard: that string is the operator's and the agent's access path into
    a long hook log (`grep -n 'timeout failures:'`) and must not drift between
    cases. A per-case header that merely "says the same thing" breaks it."""
    cases = {
        "cluster": (_stall(4), ""),
        "not_a_cluster_one": ([_failure("tests/test_a.py::test_it", "gw0", 301.0)], ""),
        "not_a_cluster_spread": (
            [
                _failure("tests/test_a.py::test_it", "gw0", 300.0),
                _failure("tests/test_b.py::test_it", "gw1", 900.0),
            ],
            "",
        ),
        "could_not_classify": (_stall(2), "no worker id reached the controller"),
    }
    failures, unclassifiable = cases[case]

    result = verdict(
        failures, ceiling_seconds=CEILING, total_workers=4, unclassifiable=unclassifiable
    )

    assert result.header.startswith(SECTION_HEADER_PREFIX)


def test_the_verdict_is_deterministic_for_the_same_input():
    """Same input, same result: a verdict assembled from a set or a dict iteration
    would reorder worker ids between runs, and an operator comparing two logs
    would read a difference that is not there."""
    first = verdict(_stall(4), ceiling_seconds=CEILING, total_workers=4)
    second = verdict(list(reversed(_stall(4))), ceiling_seconds=CEILING, total_workers=4)

    assert first.text == second.text


def test_the_verdict_does_not_mutate_the_failures_it_was_given():
    """It sorts them. Sorting the caller's list in place is invisible here and
    reorders the plugin's own collection, which the terminal summary also reads."""
    failures = list(reversed(_stall(4)))
    before = list(failures)

    verdict(failures, ceiling_seconds=CEILING, total_workers=4)

    assert failures == before


# --------------------------------------------------------------------------
# D6 - what is true of a run that stopped early
# --------------------------------------------------------------------------


def test_a_stopped_run_says_only_what_is_true_of_it():
    """D6, resolved by measurement rather than assumption (see the module
    docstring). `-x` does NOT stop the sibling workers reporting their in-flight
    failures, so the line may not say they were cut off before they could report.
    What IS still true: the run stopped, so tests the other workers had not yet
    reached could never fail, and a wider stall can read as a narrower one."""
    result = verdict(
        [_failure("tests/test_a.py::test_it", "gw0", 301.0)],
        ceiling_seconds=CEILING,
        total_workers=4,
        stopped_early=True,
    )

    assert "-x" in result.text
    assert "CI runs without" in result.text
    assert "cut off before they could report" not in result.text


def test_a_run_that_was_not_stopped_early_says_nothing_about_x():
    """ "Say it where it is true" (D6): a line printed on every run is not a
    limitation, it is noise, and CI - which runs without -x - would carry it."""
    result = verdict(
        [_failure("tests/test_a.py::test_it", "gw0", 301.0)],
        ceiling_seconds=CEILING,
        total_workers=4,
        stopped_early=False,
    )

    assert "-x" not in result.text


def test_a_full_cluster_in_a_stopped_run_is_still_a_cluster():
    """D10's sibling: the caveat annotates, it never downgrades. A stopped run
    that nonetheless produced a cluster has its answer."""
    result = verdict(_stall(4), ceiling_seconds=CEILING, total_workers=4, stopped_early=True)

    assert result.state == "cluster"


# --------------------------------------------------------------------------
# Mock honesty - the detector reads pytest-timeout's own words
# --------------------------------------------------------------------------


def test_the_detector_matches_pytest_timeouts_real_message():
    """R5: a timeout failure is identified by the plugin's own words, never
    inferred from duration - duration would also catch slow_test_ceiling.py's
    5 s ratchet breaches, which answer a different question. The string here was
    captured from the real nested run below, not written from memory."""
    assert is_timeout_failure(REAL_TIMEOUT_LONGREPR)


@pytest.mark.parametrize(
    "longrepr",
    [
        "",
        "AssertionError: assert 1 == 2",
        "SlowTestCeilingExceeded: 7.2s over the 5.0s per-test ceiling",
        "Failed: the request timed out",
        "subprocess.TimeoutExpired: Command '[...]' timed out after 30 seconds",
    ],
)
def test_the_detector_does_not_claim_an_unrelated_failure(longrepr: str):
    """The two that matter: slow_test_ceiling's own breach message (same suite,
    same shape, different question) and a `TimeoutExpired` raised BY a test about
    a subprocess it ran, which is the test's own business."""
    assert not is_timeout_failure(longrepr)


def test_a_failure_that_merely_QUOTES_a_timeout_is_not_one():
    """Observed in this module's own outer run (lg-carry-product-3289, review).

    These tests assert over a nested pytest's stdout, so when one of them fails
    its own longrepr embeds "Failed: Timeout (>3.0s) from pytest-timeout."
    verbatim - and a detector that searched anywhere inside the text recorded
    those innocent tests in the outer run's verdict section, at "38.5s master".
    A failure IS a timeout when that is its last word; one that contains the
    sentence is reporting on somebody else's timeout.
    """
    quoting = (
        "assert 'timeout failures: one stalled runner' in 'FFFF\n"
        "FAILED test_stall_sim.py::test_one - Failed: Timeout (>3.0s) from pytest-timeout.\n"
        "4 failed in 7.44s\n'"
    )

    assert not is_timeout_failure(quoting)
    # The same wording, as the failure's own last word, still is one.
    assert is_timeout_failure(f"E   {REAL_TIMEOUT_LONGREPR}\n")


# --------------------------------------------------------------------------
# R6/AC4 - the synthesised run
# --------------------------------------------------------------------------

STALL_SUITE = """\
import time


def test_one():
    time.sleep(8)


def test_two():
    time.sleep(8)


def test_three():
    time.sleep(8)


def test_four():
    time.sleep(8)
"""

#: The nested suite loads the plugin by PATH, the way `tests/conftest.py` loads
#: `.lefthook/scripts/pass_receipt.py`, so the synthesised run exercises the real
#: module rather than a copy. `sys.modules` is populated before `exec_module`
#: because a module using `from __future__ import annotations` and `@dataclass`
#: resolves its own name through `sys.modules` during class creation, and a
#: module that is not in there dies with `'NoneType' object has no attribute
#: '__dict__'` - a conftest ImportError that reads as the plugin being broken.
STALL_CONFTEST = """\
import importlib.util
import sys

_spec = importlib.util.spec_from_file_location("stall_report", {module!r})
stall_report = importlib.util.module_from_spec(_spec)
sys.modules["stall_report"] = stall_report
_spec.loader.exec_module(stall_report)


def pytest_configure(config):
    stall_report.register(config)
"""


@pytest.fixture(name="stall_suite")
def stall_suite_fixture(tmp_path: Path) -> Path:
    """A throwaway suite whose four tests all outlast a 3 s ceiling.

    Built in a fixture, not a test body: a broken builder must be an ERROR at
    setup, not a test that passed for the wrong reason.
    """
    module = Path(__file__).with_name("stall_report.py")
    (tmp_path / "conftest.py").write_text(
        STALL_CONFTEST.format(module=str(module)), encoding="utf-8"
    )
    (tmp_path / "test_stall_sim.py").write_text(STALL_SUITE, encoding="utf-8")
    return tmp_path


def _run_nested(suite: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    """pytest on `suite`, isolated from this checkout's own ini and plugins."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("GIT_DIR", "GIT_WORK_TREE", "PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS")
    }
    # The nested run must not inherit this suite's ini: `timeout = <the ceiling>`
    # is the number under test, and `tmp_path` has no pyproject.toml above it, so
    # pytest's rootdir walk finds none.
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "xdist",
            "--timeout",
            "3",
            "--timeout-method",
            "signal",
            str(suite),
            *extra,
        ],
        cwd=suite,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


@pytest.mark.slow(
    reason="a real nested pytest under -n 2 whose four tests each outlast a 3 s ceiling: "
    "~15 s measured 2026-12-17. AC4 asks for a synthesised run because a real stall "
    "cannot be reproduced on demand, and the wiring is what it proves"
)
def test_the_synthesised_run_names_a_stalled_runner_in_its_own_output(stall_suite: Path):
    """AC4: a run whose timeout failures cluster is reported as a stalled run
    rather than as N independent slow tests, named as such in the run's own
    output. Everything above tests the verdict; this tests that it is reached -
    collected on the workers, carried to the controller, and written to stdout."""
    completed = _run_nested(stall_suite, "-n", "2")

    assert "timeout failures: one stalled runner" in completed.stdout, completed.stdout
    # Four failures on two workers: xdist hands each worker its own in-flight
    # test, and both report. The count is the failures, not the workers.
    assert "not 4 independent slow tests" in completed.stdout, completed.stdout
    assert "on 2 of 2 workers (gw0, gw1)." in completed.stdout, completed.stdout
    assert "fix the stall, not the tests" in completed.stdout, completed.stdout


@pytest.mark.slow(reason="the same nested run as above; ~15 s measured 2026-12-17")
def test_the_section_is_printed_once_under_xdist_not_once_per_worker(stall_suite: Path):
    """D8 in_flight: the naive implementation prints one copy per worker, so a
    run under -n 10 prints ten. The controller-only rule (`hasattr(config,
    'workerinput')` is false) is what stops it, and -n 2 is the smallest run that
    can catch the mistake."""
    completed = _run_nested(stall_suite, "-n", "2")

    assert completed.stdout.count(SECTION_HEADER_PREFIX) == 1, completed.stdout


@pytest.mark.slow(reason="the same nested run as above; ~15 s measured 2026-12-17")
def test_dash_x_does_not_suppress_the_sibling_workers_reports(stall_suite: Path):
    """The measurement D6 made its wording conditional on, kept runnable.

    Under `-n 2 -x`, xdist reports EVERY in-flight failure before
    `dsession.Interrupted` stops the run, so both workers' timeouts reach the
    controller and the cluster forms locally. The day that changes, this fails
    and the truncated-run copy becomes load-bearing again - which is better than
    a comment asserting it that nothing checks.
    """
    completed = _run_nested(stall_suite, "-n", "2", "-x")

    assert "timeout failures: one stalled runner" in completed.stdout, completed.stdout


@pytest.mark.slow(reason="a nested pytest with no timeout failures; ~8 s measured 2026-12-17")
def test_a_green_run_prints_no_section(tmp_path: Path):
    """D8 empty, end to end: the plugin is registered and silent. Asserted on a
    run that registers it and passes, because "no section" is otherwise also what
    a plugin that failed to load looks like - which is why the two tests above
    prove it loads."""
    module = Path(__file__).with_name("stall_report.py")
    (tmp_path / "conftest.py").write_text(
        STALL_CONFTEST.format(module=str(module)), encoding="utf-8"
    )
    (tmp_path / "test_fast.py").write_text("def test_quick():\n    assert True\n", encoding="utf-8")

    completed = _run_nested(tmp_path)

    assert completed.returncode == 0, completed.stdout
    assert SECTION_HEADER_PREFIX not in completed.stdout, completed.stdout


@pytest.mark.slow(reason="the same nested run as above; ~15 s measured 2026-12-17")
def test_the_verdict_never_changes_the_runs_exit_code(stall_suite: Path):
    """D10. Converting a real four-way hang to green is the one outcome worse than
    the defect being fixed, and inflating a green run to red would teach everyone
    to ignore the section. The exit code is pytest's, untouched: these four tests
    failed on time, so it is the ordinary tests-failed code."""
    completed = _run_nested(stall_suite, "-n", "2")

    assert completed.returncode == pytest.ExitCode.TESTS_FAILED


# --------------------------------------------------------------------------
# AC4 - the phase the runner was frozen in is not the operator's question
# --------------------------------------------------------------------------

#: The same four-worker stall, except the worker was frozen inside a FIXTURE
#: rather than inside a test body.
#:
#: `timeout_func_only` is unset here and in `server/pyproject.toml`, so
#: pytest-timeout arms its timer for the whole runtest protocol
#: (`pytest_timeout.pytest_runtest_protocol`), setup and teardown included: a
#: SIGALRM during setup produces a report whose `when` is `"setup"`, which is why
#: a stall held in a fixture is still a timeout failure of the test it held. A
#: stalled machine freezes the worker wherever it happened to be, and this
#: suite's realistic hangs - subprocess waits, socket reads and lock
#: acquisitions, named in pyproject.toml's own comment beside the ceiling - are
#: fixture work at least as often as test-body work.
PHASE_STALL_SUITE = """\
import time

import pytest


@pytest.fixture
def frozen():
    {setup}
    yield
    {teardown}


def test_one(frozen):
    pass


def test_two(frozen):
    pass


def test_three(frozen):
    pass


def test_four(frozen):
    pass
"""


def _phase_stall_suite(root: Path, *, phase: str) -> Path:
    """The stall suite above, frozen in `setup` or in `teardown`."""
    module = Path(__file__).with_name("stall_report.py")
    (root / "conftest.py").write_text(STALL_CONFTEST.format(module=str(module)), encoding="utf-8")
    (root / "test_stall_sim.py").write_text(
        PHASE_STALL_SUITE.format(
            setup="time.sleep(8)" if phase == "setup" else "pass",
            teardown="time.sleep(8)" if phase == "teardown" else "pass",
        ),
        encoding="utf-8",
    )
    return root


@pytest.mark.slow(
    reason="a real nested pytest under -n 2 whose four tests each outlast a 3 s ceiling "
    "inside a fixture: ~8 s measured 2026-12-17. The phase a stall is held in is only "
    "observable from a real run, which is why this is not a unit test over verdict()"
)
@pytest.mark.parametrize("phase", ["setup", "teardown"])
def test_a_cluster_is_named_whatever_phase_the_worker_was_frozen_in(tmp_path: Path, phase: str):
    """AC4: a run whose timeout failures cluster is reported as a stalled run.

    The operator's question is "was this runner stalled", and the phase the
    worker happened to be in when the machine froze is no part of the answer. A
    verdict that only counts call-phase failures reports nothing at all on a
    four-worker stall held in fixtures - which is the stream of
    unrelated-looking timeouts this ticket exists to end, with the one line that
    would have named them as one event missing.
    """
    completed = _run_nested(_phase_stall_suite(tmp_path, phase=phase), "-n", "2")

    # The run really did produce four timeout failures, so this is a cluster the
    # verdict had the evidence for - not a suite that failed to stall.
    assert completed.stdout.count("Timeout (>3.0s) from pytest-timeout") >= 4, completed.stdout
    assert "timeout failures: one stalled runner" in completed.stdout, completed.stdout
    assert "not 4 independent slow tests" in completed.stdout, completed.stdout
