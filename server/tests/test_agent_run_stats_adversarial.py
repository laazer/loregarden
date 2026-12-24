"""Adversarial cover for the agent posterior (lg-verdict-outcome-137, S8).

The inherited suite pins the two numbers the criterion names and one
thin-against-thick comparison. Three things it leaves open, in rough order of
how much they would cost on screen:

1. **The Undetermined run is never built.** Its `ungraded` fixture writes runs
   with no rung *and no stamp* — "nobody has graded this yet". The other
   ungraded population is the run that WAS graded and found undeterminable: a
   NULL rung with `observed_outcome_at` set. 1,180 of 14,533 live rows are that
   shape. A denominator written `observed_outcome_at IS NOT NULL` counts them
   as graded with a null rung, and a null rung sums as zero not-clean — which
   is a clean pass by arithmetic. Every inherited test passes.
2. **Two pinned quantiles are a lookup table of two.** They are also both drawn
   from one tail each. The mirror case (an agent whose single run was NOT clean)
   is the one the table will actually alarm on, and nothing pins it. Four more
   exact quantiles here, each computed independently, plus a symmetry property
   that needs no constant at all — a symmetric sample must give an interval
   symmetric about one half, which no special-cased table can fake.
3. **Nothing asserts the figures are finite.** A hand-rolled regularized
   incomplete beta is roughly thirty lines of continued fraction and a bisection
   inverse (scipy is not installed). Its failure mode is not a wrong answer, it
   is `nan`, `inf`, or a bisection that returns its bracket — and `nan`
   propagates through JSON as `NaN`, through the client's `Math.round` as `NaN`,
   and onto the screen as `NaN%`. The grid below asserts every figure of every
   row is finite and ordered, at sample sizes from 1 to 600.

Every value is enumerated, never sampled: a failure here reproduces exactly.
"""

from __future__ import annotations

import json
import math
from itertools import product

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import OutcomeRung, RunStatus, UndeterminedReason, utcnow
from sqlmodel import Session
from tests.factories import make_agent_run, make_workspace

TOLERANCE = 1e-5

#: Exact 2.5th/97.5th Beta quantiles under the Jeffreys prior
#: Beta(not_clean + 0.5, clean + 0.5), computed independently of the
#: implementation and reproducing the criterion's two pinned pairs to the
#: decimal. `(clean, not_clean): (lower, upper)`.
PINNED = {
    # The criterion's own two, restated so this module fails for the same
    # reason the inherited one does if the quantiles are ever special-cased.
    (1, 0): (0.000386, 0.853254),
    (163, 133): (0.393380, 0.506255),
    # The mirror of the first: one run, and it was NOT clean. Beta(1.5, 0.5).
    # This is the row the alert fires on, and the normal approximation puts its
    # lower bound above 1.0 — off the end of the scale the cell prints.
    (0, 1): (0.146746, 0.999614),
    # Ten clean runs, none of them not-clean. Beta(0.5, 10.5): the width has
    # come in from 85pp to 22pp, which is the fade MIN_RUNS_FOR_RATE used to
    # draw, drawn by the evidence instead of by a step at ten.
    (10, 0): (0.000048, 0.217196),
    # Two of four. Beta(2.5, 2.5), the smallest symmetric case.
    (2, 2): (0.122754, 0.877246),
}

#: A symmetric sample must give an interval symmetric about one half, at every
#: size. No constant to special-case, and the 300 case is also the numeric
#: stress: a + b = 601 is where an unguarded `exp(lgamma(...))` underflows.
SYMMETRIC = [1, 2, 10, 300]

#: The grid the finiteness and ordering properties run over.
GRID = [
    (clean, not_clean)
    for clean, not_clean in product((0, 1, 2, 5, 40), (0, 1, 2, 5, 40))
    if clean + not_clean > 0
]


def _ws(session: Session, slug: str):
    return make_workspace(session, slug=slug)


def _run(session, workspace, agent_id: str, code: str, **fields):
    return make_agent_run(
        session,
        workspace_id=workspace.id,
        agent_id=agent_id,
        run_code=code,
        **fields,
    )


def _graded(
    session: Session,
    agent_id: str,
    *,
    clean: int = 0,
    autofix: int = 0,
    rerouted: int = 0,
    blocked: int = 0,
    slug: str = "adv",
) -> None:
    """Finished runs each carrying the rung the control plane observed."""
    workspace = _ws(session, slug)
    rungs = (
        [OutcomeRung.CLEAN_PASS] * clean
        + [OutcomeRung.PASSED_AFTER_AUTOFIX] * autofix
        + [OutcomeRung.REROUTED] * rerouted
        + [OutcomeRung.BLOCKED] * blocked
    )
    for index, rung in enumerate(rungs):
        _run(
            session,
            workspace,
            agent_id,
            f"{agent_id}-g{index}",
            status=RunStatus.SUCCEEDED,
            observed_outcome=rung,
            observed_outcome_at=utcnow(),
        )


def _undetermined(
    session: Session,
    agent_id: str,
    count: int,
    *,
    reason: UndeterminedReason = UndeterminedReason.NOTHING_TO_MEASURE,
    status: RunStatus = RunStatus.CANCELLED,
    slug: str = "adv",
) -> None:
    """Runs the pass DID grade, and found undeterminable: no rung, a reason, and
    a stamp. The shape the inherited `ungraded` fixture never builds."""
    workspace = _ws(session, slug)
    for index in range(count):
        _run(
            session,
            workspace,
            agent_id,
            f"{agent_id}-u{index}",
            status=status,
            observed_outcome=None,
            observed_undetermined=reason,
            observed_outcome_at=utcnow(),
        )


def _ungraded(session: Session, agent_id: str, count: int, *, slug: str = "adv") -> None:
    """Finished, and nobody has graded them yet: all three columns NULL."""
    workspace = _ws(session, slug)
    for index in range(count):
        _run(
            session,
            workspace,
            agent_id,
            f"{agent_id}-p{index}",
            status=RunStatus.SUCCEEDED,
        )


def _by_agent(client: TestClient) -> dict[str, dict]:
    response = client.get("/api/studio/agent-run-stats")
    assert response.status_code == 200
    return {row["agent_id"]: row for row in response.json()}


# ---------------------------------------------------------------------------
# The Undetermined run: graded, and carrying no rung.
# ---------------------------------------------------------------------------


def test_a_run_graded_undeterminable_is_outside_the_posterior(
    client: TestClient, db_session: Session
) -> None:
    """Four clean, four not-clean, and four the pass graded undeterminable. The
    rate is 50% over 8 graded runs.

    If the denominator reads `observed_outcome_at IS NOT NULL` the Undetermined
    four join it, their NULL rung sums as zero not-clean, and the rate becomes
    4 of 12 — 33%. An agent that is not clean half the time prints as a third,
    which is below `FAILURE_RATE_ALERT`'s printed 15% comparison on nothing but
    rows that say "we could not tell"."""
    _graded(db_session, "repair", clean=4, rerouted=4)
    _undetermined(db_session, "repair", 4)

    row = _by_agent(client)["repair"]

    assert (row["graded"], row["not_clean"]) == (8, 4)
    assert row["observed_rate"] == pytest.approx(0.5)
    assert row["ungraded"] == 4


def test_graded_and_ungraded_still_account_for_every_finished_run(
    client: TestClient, db_session: Session
) -> None:
    """S8's stated invariant, over all three populations at once: graded,
    graded-undeterminable, and not graded yet. The inherited test builds only
    the first and the third, so an implementation that forgot the middle one
    satisfies it and breaks the identity here."""
    _graded(db_session, "planner", clean=3, blocked=2)
    _undetermined(db_session, "planner", 7)
    _ungraded(db_session, "planner", 5)

    row = _by_agent(client)["planner"]

    assert row["graded"] == 5
    assert row["ungraded"] == 12
    assert row["graded"] + row["ungraded"] == row["runs"] == 17


def test_an_agent_whose_every_run_was_undeterminable_has_no_rate(
    client: TestClient, db_session: Session
) -> None:
    """Not 0%, and not 100%. Nothing was measured, so there is no rate to print
    and nothing for the alert to compare."""
    _undetermined(db_session, "gatekeeper", 6)

    row = _by_agent(client)["gatekeeper"]

    assert (row["graded"], row["ungraded"], row["runs"]) == (0, 6, 6)
    assert (row["observed_rate"], row["lower_bound"], row["upper_bound"]) == (None, None, None)
    assert (row["dominant_rung"], row["dominant_rung_count"]) == (None, 0)


def test_a_cancelled_run_is_a_finished_run_that_carries_no_rung(
    client: TestClient, db_session: Session
) -> None:
    """`FINISHED` has always included CANCELLED, and the inherited fixtures only
    ever write SUCCEEDED. A cancelled run is in `runs` and in `ungraded`, and it
    must not reach the numerator or the denominator of the rate."""
    _graded(db_session, "static_qa", clean=2)
    _undetermined(db_session, "static_qa", 3, status=RunStatus.CANCELLED)

    row = _by_agent(client)["static_qa"]

    assert (row["runs"], row["graded"], row["ungraded"]) == (5, 2, 3)
    assert row["observed_rate"] == pytest.approx(0.0)


def test_a_run_awaiting_permission_is_in_no_count_at_all(
    client: TestClient, db_session: Session
) -> None:
    """`AWAITING_PERMISSION` is a `RunStatus` member that is neither finished nor
    one of the two the inherited test checks, so an `in (QUEUED, RUNNING)` test
    for "still going" lets it through as finished and ungraded. It is the status
    every run sits in while the approval inbox waits for a person."""
    _graded(db_session, "security_reviewer", clean=1)
    _run(
        db_session,
        _ws(db_session, "adv"),
        "security_reviewer",
        "awaiting",
        status=RunStatus.AWAITING_PERMISSION,
    )

    row = _by_agent(client)["security_reviewer"]

    assert (row["runs"], row["graded"], row["ungraded"]) == (1, 1, 0)


# ---------------------------------------------------------------------------
# The quantiles: more than two, and a property that needs no constant.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("sample", "expected"), sorted(PINNED.items()), ids=lambda key: str(key))
def test_the_interval_is_the_exact_beta_quantile_at_every_pinned_sample(
    client: TestClient, db_session: Session, sample, expected
) -> None:
    """Five exact pairs rather than two. Two can be a lookup table; five across
    both tails, two sample sizes and the symmetric case cannot be, and each was
    computed outside the implementation."""
    clean, not_clean = sample
    _graded(db_session, "pinned", clean=clean, rerouted=not_clean)

    row = _by_agent(client)["pinned"]

    assert (row["graded"], row["not_clean"]) == (clean + not_clean, not_clean)
    assert (row["lower_bound"], row["upper_bound"]) == pytest.approx(expected, abs=TOLERANCE)


@pytest.mark.parametrize("half", SYMMETRIC)
def test_a_symmetric_sample_gives_an_interval_symmetric_about_one_half(
    client: TestClient, db_session: Session, half
) -> None:
    """`Beta(n + .5, n + .5)` is symmetric, so its 2.5th and 97.5th quantiles
    must sum to exactly one. No pinned constant to special-case, and it holds at
    every size — including 300 against 300, where `a + b` is 601 and an
    unguarded `exp(lgamma(a + b) - ...)` underflows to zero, which turns the
    bisection inverse into a return of its own bracket."""
    _graded(db_session, "mirror", clean=half, rerouted=half)

    row = _by_agent(client)["mirror"]

    assert row["observed_rate"] == pytest.approx(0.5)
    assert row["lower_bound"] + row["upper_bound"] == pytest.approx(1.0, abs=TOLERANCE)
    assert row["lower_bound"] < 0.5 < row["upper_bound"]


def test_the_interval_narrows_monotonically_as_the_evidence_thickens(
    client: TestClient, db_session: Session
) -> None:
    """Four samples at the same 50% rate and four sizes. The inherited test
    compares two, which a width that depended on the rate alone and added a
    single constant would still satisfy; a monotone chain of four would not."""
    for half in SYMMETRIC:
        _graded(db_session, f"n{half}", clean=half, rerouted=half, slug=f"adv-{half}")

    rows = _by_agent(client)
    widths = [
        rows[f"n{half}"]["upper_bound"] - rows[f"n{half}"]["lower_bound"] for half in SYMMETRIC
    ]

    assert widths == sorted(widths, reverse=True)
    assert len(set(widths)) == len(widths)


# ---------------------------------------------------------------------------
# Finiteness and ordering, over a grid — the failure mode is nan, not a wrong
# answer, and nan reaches the screen as "NaN%".
# ---------------------------------------------------------------------------


@pytest.fixture(name="grid_response", scope="module")
def grid_response_fixture() -> dict[str, str]:
    """The grid's response body, once read: filled by the first `grid_rows` on this worker."""
    return {}


@pytest.fixture(name="grid_rows")
def grid_rows_fixture(request: pytest.FixtureRequest, grid_response) -> dict[str, dict]:
    """One agent per grid cell, in one workspace, read in one request.

    480 runs through the app cost ~1.5s, and 96 tests read the same grid. The
    rows are a pure function of the runs written here, so the first test on a
    worker builds and reads them, through `client` on its own database as
    before, and keeps the response body as text. Every test parses its own
    copy of that text: no test can see another's mutation of the rows.
    """
    if "body" not in grid_response:
        client: TestClient = request.getfixturevalue("client")
        db_session: Session = request.getfixturevalue("db_session")
        for clean, not_clean in GRID:
            _graded(
                db_session,
                f"a-{clean}-{not_clean}",
                clean=clean,
                rerouted=not_clean,
                slug="adv-grid",
            )
        response = client.get("/api/studio/agent-run-stats")
        assert response.status_code == 200
        grid_response["body"] = response.text
    return {row["agent_id"]: row for row in json.loads(grid_response["body"])}


@pytest.mark.parametrize(("clean", "not_clean"), GRID, ids=lambda n: str(n))
def test_every_posterior_figure_is_finite_and_in_order(grid_rows, clean, not_clean) -> None:
    """24 samples from 1 to 80 graded runs, across both edges (no clean run at
    all, no not-clean run at all). For each: every figure finite, and the
    credible interval ordered and inside [0, 1].

    A cell that prints `45% (51-39%)` is not a rounding error, it is a quantile
    inverter with its tails swapped, and the client renders what it is sent. A
    cell that prints `NaN%` is the continued fraction having underflowed, which
    is this arithmetic's actual failure mode: scipy is not installed, so the
    regularized incomplete beta and its bisection inverse are hand-rolled."""
    row = grid_rows[f"a-{clean}-{not_clean}"]
    lower, upper, rate = row["lower_bound"], row["upper_bound"], row["observed_rate"]

    for name, value in (("lower", lower), ("upper", upper), ("rate", rate)):
        assert value is not None, f"{name} is null on a graded agent"
        assert math.isfinite(value), f"{name} is {value!r}"
    assert 0.0 <= lower <= upper <= 1.0
    assert rate == pytest.approx(not_clean / (clean + not_clean))


@pytest.mark.parametrize(("clean", "not_clean"), GRID, ids=lambda n: str(n))
def test_the_interval_contains_the_posterior_mean_at_every_sample(
    grid_rows, clean, not_clean
) -> None:
    """The invariant that actually holds everywhere, and the one worth asserting:
    a central 95% interval must contain its own distribution's mean, which under
    the Jeffreys prior is `(not_clean + .5) / (graded + 1)` exactly.

    This is strictly stronger than bracketing the rate, because it is computed
    from the two posterior parameters: an interval built from the wrong alpha
    and beta — the clean count where the not-clean count belongs, a prior of 1
    where the criterion pins Jeffreys' half — lands outside the mean it is
    supposed to be centred on, at most of these 24 samples."""
    row = grid_rows[f"a-{clean}-{not_clean}"]
    graded = clean + not_clean
    mean = (not_clean + 0.5) / (graded + 1.0)

    assert row["lower_bound"] <= mean <= row["upper_bound"]


@pytest.mark.parametrize(
    ("clean", "not_clean"), [(c, n) for c, n in GRID if c and n], ids=lambda n: str(n)
)
def test_the_interval_brackets_the_observed_rate_away_from_the_edges(
    grid_rows, clean, not_clean
) -> None:
    """The rate is inside its printed interval at every sample that has seen both
    a clean run and a not-clean one — 16 of the 24."""
    row = grid_rows[f"a-{clean}-{not_clean}"]

    assert row["lower_bound"] <= row["observed_rate"] <= row["upper_bound"]


@pytest.mark.parametrize("not_clean", [1, 2, 5, 40])
def test_an_agent_with_no_clean_run_prints_a_rate_above_its_own_interval(
    grid_rows, not_clean
) -> None:
    """**The inherited suite's one over-claim, pinned so nobody generalises it.**
    `test_the_interval_brackets_the_rate_and_narrows_with_evidence` is named for
    a property that is FALSE at the two edges, and only passes because both its
    fixtures are interior (8/2 and 80/20).

    At the edges the prior pulls the interval off the rate on purpose: an agent
    with 1 not-clean run of 1 has an observed rate of 100% and an interval of
    15-99.96%, because 100% is not a credible claim from one run. So the cell
    really does print `100% (15-100%)` — that is correct, and it is the whole
    argument for the interval replacing `MIN_RUNS_FOR_RATE`.

    It is pinned here because the alternative readings are both plausible and
    both wrong: clamping the interval out to the rate, or clamping the rate in
    to the bound. Either would hide the one-run case the fade used to hide."""
    row = grid_rows[f"a-0-{not_clean}"]

    assert row["observed_rate"] == pytest.approx(1.0)
    assert row["upper_bound"] < 1.0
    assert row["lower_bound"] < row["observed_rate"]


@pytest.mark.parametrize("clean", [1, 2, 5, 40])
def test_an_agent_with_no_not_clean_run_prints_a_rate_below_its_own_interval(
    grid_rows, clean
) -> None:
    """The mirror edge, and the one the live table shows twice: an agent whose
    only run was clean prints 0% on an interval that starts just above nought
    and runs to 85%. The lower bound must be strictly greater than zero —
    a bound clamped to 0.0 reads as "measured, and certainly never fails"."""
    row = grid_rows[f"a-{clean}-0"]

    assert row["observed_rate"] == pytest.approx(0.0)
    assert row["lower_bound"] > 0.0
    assert row["upper_bound"] > row["observed_rate"]


@pytest.mark.parametrize(("clean", "not_clean"), GRID, ids=lambda n: str(n))
def test_no_count_on_the_row_can_contradict_another(grid_rows, clean, not_clean) -> None:
    """The counts are what the table prints beside the rate, and a reader
    comparing them is the first person to notice an off-by-one: not-clean can
    never exceed graded, and the dominant rung's count can never exceed the
    not-clean runs it is a subset of."""
    row = grid_rows[f"a-{clean}-{not_clean}"]

    assert 0 <= row["not_clean"] <= row["graded"] == clean + not_clean
    assert row["dominant_rung_count"] <= row["not_clean"]
    assert (row["dominant_rung"] is None) == (row["dominant_rung_count"] == 0)
