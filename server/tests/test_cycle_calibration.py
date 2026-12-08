"""S/M/L calibrated to cycles, and tokens per cycle as a diagnostic that is never zero.

`lg-cycles-one-2852` AC3 and AC4.

**AC3.** Per `WorkKind`, `EstimateSize.SMALL/MEDIUM/LARGE` map to the **terciles**
of that kind's finished pieces' cycle distribution, each band reported as *that
band's* median beside the number of pieces the figure rests on. A band with
fewer than 3 pieces reports None and still reports its n, so a kind with fewer
than 9 finished pieces reports None for all three bands.

**AC4.** Tokens per cycle is `None` — never 0 — whenever any run counted as one
of the piece's attempts has no measured usage, when its cycles are 0, or when
they are None. Measured: 235 of the 742 live pieces with runs (32%) have at
least one unmeasured run, so `None` is the common answer and not the edge case.
A piece above **2.0×** its kind's median is an oversized candidate, over a
sample of at least **5 pieces that have a figure**.

Two rules the spec left to this stage, pinned here and reported as assumptions:

* **Tercile sizes.** For a count not divisible by three the bands are as equal
  as possible with the remainder going to the *lower* bands, so
  `len(SMALL) >= len(MEDIUM) >= len(LARGE)`. Eight pieces split 3/3/2.
* **The numerator of tokens-per-cycle** is the usage of the runs that *counted
  as attempts*. A discarded run's tokens are not in it, and a discarded run
  having no usage does not make the figure None — the piece's trips are what the
  ratio is about.

The fixtures use a one-attemptable-stage workflow so a piece's cycle value is
exactly its run count. That makes the tercile arithmetic readable; it is not a
claim about real workflows, which `test_cycle_accounting.py` covers.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import (
    BlockKind,
    RunStatus,
    TicketState,
    WorkflowTemplate,
    WorkKind,
    Workspace,
)
from loregarden.models.domain.calibration import FittedState, OversizedSkip
from loregarden.models.domain.estimate_sizes import EstimateSize
from loregarden.services import cycle_calibration
from loregarden.services.cycle_calibration import (
    MIN_BAND_PIECES,
    MIN_OVERSIZED_SAMPLE,
    OVERSIZED_MULTIPLE,
    calibration_for_kind,
    oversized_candidates,
    oversized_report,
    tokens_per_cycle,
)
from sqlmodel import Session
from tests.cycle_fixtures import (
    attemptable_stages,
    make_cycles_workspace,
    make_piece,
    make_run,
    make_template,
)

#: One attemptable stage plus the agentless marker, so cycles == run count.
ONE = attemptable_stages(1)

SIZES = (EstimateSize.SMALL, EstimateSize.MEDIUM, EstimateSize.LARGE)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="world")
def world_fixture(session) -> tuple[Workspace, WorkflowTemplate]:
    template = make_template(session, slug="one-stage", stages=ONE)
    return make_cycles_workspace(session, template), template


def piece_costing(
    session,
    world,
    name: str,
    *,
    trips: int,
    kind: WorkKind = WorkKind.BUILD,
    state: TicketState = TicketState.DONE,
    tokens_each: int | None = 1_000,
):
    """A finished piece whose cycles equal `trips`, each trip costing `tokens_each`.

    `tokens_each=None` leaves that trip's usage unmeasured, which is what makes
    the piece's tokens-per-cycle unknown.
    """
    workspace, template = world
    piece = make_piece(
        session, workspace, template, external_id=name, stages=ONE, state=state, kind=kind
    )
    for n in range(trips):
        make_run(
            session,
            piece,
            stage_key="s1",
            agent_id="s1_agent",
            run_code=f"{name}-{n}",
            input_tokens=tokens_each,
            output_tokens=0 if tokens_each is not None else None,
        )
    return piece


def bands(session, kind: WorkKind = WorkKind.BUILD):
    calibration = calibration_for_kind(session, kind)
    return {band.size: band for band in calibration.bands}


# ---------------------------------------------------------------------------
# AC3 — the bands
# ---------------------------------------------------------------------------


def test_bands_are_terciles_with_their_own_sample_sizes(session, world):
    """AC3. Thirty finished pieces costing 1..30 cycles give three band medians."""
    for trips in range(1, 31):
        piece_costing(session, world, f"b{trips:02d}", trips=trips)

    by_size = bands(session)

    assert [by_size[size].sample_size for size in SIZES] == [10, 10, 10]
    assert sum(by_size[size].sample_size for size in SIZES) == 30
    assert by_size[EstimateSize.SMALL].expected_cycles == pytest.approx(5.5)
    assert by_size[EstimateSize.MEDIUM].expected_cycles == pytest.approx(15.5)
    assert by_size[EstimateSize.LARGE].expected_cycles == pytest.approx(25.5)


def test_bands_are_non_decreasing_not_strictly_ascending(session, world):
    """AC3. A degenerate distribution legitimately puts equal values side by side.

    400 of 624 live finished pieces sit at exactly 1.0, so a test that demanded
    strictly ascending band medians would fail on production's own shape. Nine
    identical pieces must give three equal medians, not an error and not a
    smoothed curve.
    """
    for n in range(9):
        piece_costing(session, world, f"flat{n}", trips=1)

    figures = [bands(session)[size].expected_cycles for size in SIZES]

    assert figures == [1.0, 1.0, 1.0]
    assert all(a <= b for a, b in zip(figures, figures[1:]))


def test_a_kind_with_two_finished_pieces_reports_none_for_every_band_and_still_reports_n(
    session, world
):
    """AC3. Below the floor the figure is None — and the n is still reported.

    Reporting the n is the point: "no figure" and "no evidence" are different
    answers, and a band that reported neither would be indistinguishable from a
    kind nobody has worked.
    """
    piece_costing(session, world, "a", trips=1)
    piece_costing(session, world, "b", trips=4)

    by_size = bands(session)

    assert [by_size[size].expected_cycles for size in SIZES] == [None, None, None]
    assert sum(by_size[size].sample_size for size in SIZES) == 2
    assert calibration_for_kind(session, WorkKind.BUILD).finished_pieces == 2


def test_a_band_of_two_pieces_reports_none_while_its_siblings_report_figures(session, world):
    """AC3. The floor is per band, not per kind.

    Eight pieces split 3/3/2 — the remainder goes to the lower bands — so SMALL
    and MEDIUM clear the floor of 3 and LARGE does not. A per-kind floor would
    report three figures, one of which rests on two pieces.
    """
    for trips in range(1, 9):
        piece_costing(session, world, f"c{trips}", trips=trips)

    by_size = bands(session)

    assert [by_size[size].sample_size for size in SIZES] == [3, 3, 2]
    assert by_size[EstimateSize.SMALL].expected_cycles == pytest.approx(2.0)
    assert by_size[EstimateSize.MEDIUM].expected_cycles == pytest.approx(5.0)
    assert by_size[EstimateSize.LARGE].expected_cycles is None
    assert by_size[EstimateSize.LARGE].sample_size == 2


def test_a_kind_with_no_finished_pieces_reports_three_none_bands(session, world):
    """AC3. A kind nobody has finished answers, rather than raising or vanishing.

    Measured: finished pieces with runs exist for build (n=561) and fix (n=93)
    only — scaffold, investigate and renovate have none — so this is three of the
    five kinds' real answer today.
    """
    piece_costing(session, world, "built", trips=1)

    calibration = calibration_for_kind(session, WorkKind.SCAFFOLD)

    assert calibration.kind is WorkKind.SCAFFOLD
    assert [band.size for band in calibration.bands] == list(SIZES)
    assert [band.expected_cycles for band in calibration.bands] == [None, None, None]
    assert [band.sample_size for band in calibration.bands] == [0, 0, 0]
    assert calibration.finished_pieces == 0


def test_wont_do_pieces_are_not_calibration_evidence(session, world):
    """AC3. A piece nobody finished is not evidence of what finishing costs.

    The spec's own answered question: "finished" is `DONE`, excluding `WONT_DO`.
    A `wont_do` piece abandoned after one stage would drag every band down.
    """
    for n in range(9):
        piece_costing(session, world, f"done{n}", trips=3)
    for n in range(9):
        piece_costing(session, world, f"abandoned{n}", trips=1, state=TicketState.WONT_DO)

    by_size = bands(session)

    assert sum(by_size[size].sample_size for size in SIZES) == 9
    assert [by_size[size].expected_cycles for size in SIZES] == [3.0, 3.0, 3.0]


def test_only_the_kinds_own_pieces_set_its_bands(session, world):
    """Weakness: calibrating over every finished piece and labelling it per kind.

    `fix` pieces are cheaper than `build` ones; pooling them reports one curve
    under five names.
    """
    for n in range(9):
        piece_costing(session, world, f"build{n}", trips=10, kind=WorkKind.BUILD)
    for n in range(9):
        piece_costing(session, world, f"fix{n}", trips=1, kind=WorkKind.FIX)

    assert [bands(session, WorkKind.BUILD)[s].expected_cycles for s in SIZES] == [10.0] * 3
    assert [bands(session, WorkKind.FIX)[s].expected_cycles for s in SIZES] == [1.0] * 3


def test_a_bands_figure_is_its_own_median_not_the_kinds(session, world):
    """Weakness: reporting the kind's overall median in all three bands.

    Nine pieces at 1, 1, 1, 2, 2, 2, 90, 90, 90: the kind's median is 2 and the
    three band medians are 1, 2 and 90. An implementation that computed one
    median and copied it would pass every "three figures, non-decreasing" check.
    """
    for n, trips in enumerate([1, 1, 1, 2, 2, 2, 90, 90, 90]):
        piece_costing(session, world, f"skew{n}", trips=trips)

    figures = [bands(session)[size].expected_cycles for size in SIZES]

    assert figures == [1.0, 2.0, 90.0]


def test_the_band_floor_is_three_pieces(session, world):
    """The floor is a named constant, mirroring `run_duration_stats.MIN_SAMPLES`.

    The plan cited that constant as 5; read at source it is 3, and this ticket
    carries the corrected number. Pinned so the correction cannot silently
    revert.
    """
    assert MIN_BAND_PIECES == 3


# ---------------------------------------------------------------------------
# AC4 — tokens per cycle, and oversized candidates
# ---------------------------------------------------------------------------


def test_tokens_per_cycle_is_a_figure_when_every_counted_run_is_measured(session, world):
    """AC4. Two trips at 1,000 tokens each is 1,000 tokens per cycle."""
    piece = piece_costing(session, world, "measured", trips=2, tokens_each=1_000)

    assert tokens_per_cycle(session, piece.id) == pytest.approx(1_000.0)


def test_tokens_per_cycle_is_none_when_any_counted_run_is_unmeasured(session, world):
    """AC4. One unmeasured run among the attempts makes the whole ratio unknown.

    Explicitly `is None` and explicitly not 0: an unknown numerator divided by a
    known denominator is unknown, and 0 would read as "this piece was free".
    """
    workspace, template = world
    piece = make_piece(session, workspace, template, external_id="partly", stages=ONE)
    make_run(session, piece, stage_key="s1", agent_id="s1_agent", run_code="m", input_tokens=1_000)
    make_run(
        session,
        piece,
        stage_key="s1",
        agent_id="s1_agent",
        run_code="u",
        input_tokens=None,
        output_tokens=None,
    )

    figure = tokens_per_cycle(session, piece.id)

    assert figure is None
    assert figure != 0
    assert figure != 0.0


def test_tokens_per_cycle_is_none_at_zero_cycles(session, world):
    """AC4. No trips means no ratio — not a division by zero, and not 0."""
    workspace, template = world
    piece = make_piece(
        session, workspace, template, external_id="unstarted", stages=ONE, state=TicketState.BACKLOG
    )

    assert tokens_per_cycle(session, piece.id) is None


def test_tokens_per_cycle_is_none_when_cycles_are_none(session, world):
    """AC4. A piece with no attemptable stage has no denominator either.

    The third of AC4's three None conditions, which is the one an implementation
    that only guarded division-by-zero would miss.
    """
    from tests.cycle_fixtures import DONE_STAGE

    workspace, _ = world
    marker_only = [DONE_STAGE]
    marker_template = make_template(session, slug="markers", stages=marker_only)
    piece = make_piece(
        session, workspace, marker_template, external_id="no-stages", stages=marker_only
    )

    assert tokens_per_cycle(session, piece.id) is None


def test_a_discarded_runs_usage_is_not_in_the_ratio(session, world):
    """Weakness: summing every run's tokens instead of the counted attempts'.

    AC4 says "any run **counted as one of its attempts**". A harness-failed run
    that burned tokens before dying is not an attempt, so neither its tokens nor
    its measurement status belong in the ratio — and an unmeasured ask run must
    not null a figure that is otherwise complete.
    """
    piece = piece_costing(session, world, "clean", trips=1, tokens_each=1_000)
    make_run(
        session,
        piece,
        stage_key="s1",
        agent_id="s1_agent",
        run_code="harness",
        status=RunStatus.FAILED,
        failure_kind=BlockKind.HARNESS,
        input_tokens=50_000,
        output_tokens=0,
    )
    make_run(
        session,
        piece,
        stage_key="s1",
        agent_id="s1_agent",
        run_code="ask",
        asked_by_run_id="whoever",
        input_tokens=None,
        output_tokens=None,
    )

    assert tokens_per_cycle(session, piece.id) == pytest.approx(1_000.0)


def test_a_candidate_names_the_median_multiple_and_sample_it_rests_on(session, world):
    """AC4. An oversized candidate is reported with everything needed to judge it.

    A bare "this piece is oversized" is not actionable: the reader has to see
    the median it is being compared to and how many pieces that median rests on.
    """
    for n in range(5):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    fat = piece_costing(session, world, "fat", trips=1, tokens_each=10_000)

    candidates = oversized_candidates(session)

    assert [c.ticket_id for c in candidates] == [fat.id]
    candidate = candidates[0]
    assert candidate.kind is WorkKind.BUILD
    assert candidate.tokens_per_cycle == pytest.approx(10_000.0)
    assert candidate.kind_median == pytest.approx(1_000.0)
    assert candidate.multiple == pytest.approx(10.0)
    assert candidate.sample_size == 6


def test_the_threshold_carries_an_unfitted_declared_calibration_record(session, world):
    """AC4. 2.0× was declared, not fitted, and the record says so.

    Nothing in the data picks 2.0 over 1.5 or 3.0. The record is what lets the
    multiple be fitted later against a measurement, instead of accumulating as
    "this is simplified".
    """
    for n in range(5):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    piece_costing(session, world, "fat", trips=1, tokens_each=10_000)

    record = oversized_candidates(session)[0].calibration

    assert record.fitted_state is FittedState.UNFITTED_DECLARED
    assert record.method, "the record names the rule it describes"
    assert OVERSIZED_MULTIPLE == 2.0


def test_a_kind_with_four_measured_pieces_reports_no_median_and_no_candidates(session, world):
    """AC4. The oversized sample floor is five pieces that HAVE a figure.

    Five rather than three because 32% of pieces have an unmeasured run and drop
    out, so the sample is thinner than a piece count suggests. Four measured
    pieces plus one wildly expensive one is exactly the shape that would invent
    a candidate from nothing.
    """
    for n in range(3):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    piece_costing(session, world, "fat", trips=1, tokens_each=10_000)

    assert MIN_OVERSIZED_SAMPLE == 5
    assert oversized_candidates(session) == []


def test_unmeasured_pieces_do_not_count_toward_the_oversized_sample(session, world):
    """Weakness: counting pieces, not pieces that have a figure.

    Six finished pieces exist, which clears a row-counting floor of five, but
    three of them have an unmeasured run and drop out. Over the three that
    remain the median is 1,000 and the 10,000 piece is 10× it — so a row-counting
    implementation reports a candidate off a sample of three, which is exactly
    what the floor of five exists to prevent (32% of live pieces drop out).
    """
    for n in range(3):
        piece_costing(session, world, f"unknown{n}", trips=1, tokens_each=None)
    for n in range(2):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    piece_costing(session, world, "fat", trips=1, tokens_each=10_000)

    assert oversized_candidates(session) == []


def test_a_piece_whose_only_run_was_discarded_has_no_ratio(session, world):
    """Weakness: dividing measured tokens by a cycle count of zero.

    A harness-failed run burned 50,000 tokens and attempted nothing, so the
    piece has usage and no trips. The ratio is unknown — not zero, not the raw
    token total, and not a ZeroDivisionError on a piece an operator can reach.
    """
    workspace, template = world
    piece = make_piece(session, workspace, template, external_id="burnt", stages=ONE)
    make_run(
        session,
        piece,
        stage_key="s1",
        agent_id="s1_agent",
        run_code="harness",
        status=RunStatus.FAILED,
        failure_kind=BlockKind.HARNESS,
        input_tokens=50_000,
        output_tokens=0,
    )

    assert tokens_per_cycle(session, piece.id) is None


def test_a_piece_exactly_at_twice_the_median_is_not_a_candidate(session, world):
    """Weakness: `>=` where AC4 says "exceeds".

    The boundary is the only place the threshold's direction is visible. Five
    pieces at 1,000 and one at exactly 2,000 keeps the median at 1,000; the
    2,000 piece is at the line, not over it.
    """
    for n in range(5):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    piece_costing(session, world, "edge", trips=1, tokens_each=2_000)

    assert [c.ticket_id for c in oversized_candidates(session)] == []


def test_a_piece_just_over_twice_the_median_is_a_candidate(session, world):
    """The other side of the same boundary, so the test above cannot pass by
    reporting no candidate ever."""
    for n in range(5):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    over = piece_costing(session, world, "over", trips=1, tokens_each=2_100)

    assert [c.ticket_id for c in oversized_candidates(session)] == [over.id]


def test_the_median_is_computed_within_the_kind(session, world):
    """Weakness: one workspace-wide median behind every kind's candidates.

    `fix` pieces here cost ten times what `build` pieces do. Pooled, the median
    lands between them and every expensive kind reads as oversized while every
    cheap one hides.
    """
    for n in range(5):
        piece_costing(session, world, f"build{n}", trips=1, tokens_each=1_000, kind=WorkKind.BUILD)
    for n in range(5):
        piece_costing(session, world, f"fix{n}", trips=1, tokens_each=10_000, kind=WorkKind.FIX)

    assert oversized_candidates(session) == []


def test_candidates_are_the_same_on_a_second_call(session, world):
    """Weakness: a nondeterministic order, or state carried between calls.

    Same input, same result — including the order, so a caller can diff two
    reports without sorting them itself.
    """
    for n in range(5):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    for n in range(3):
        piece_costing(session, world, f"fat{n}", trips=1, tokens_each=10_000 + n)

    first = [(c.ticket_id, c.multiple) for c in oversized_candidates(session)]
    second = [(c.ticket_id, c.multiple) for c in oversized_candidates(session)]

    assert len(first) == 3
    assert first == second


# ---------------------------------------------------------------------------
# AC7 — a kind whose median cost per cycle is exactly 0.0
# ---------------------------------------------------------------------------
#
# `run_token_usage` keeps "nobody measured this run" and "this run measured
# zero" deliberately distinct: `total_tokens == 0` with `unmeasured_runs == 0`
# is a *figure*, so it enters the kind's sample and can be its median. Dividing
# by that median is a ZeroDivisionError, and a kind of five measured-zero pieces
# and one positive one is the smallest database that reaches it.
#
# The behaviour pinned here, the two answers this stage chose over a silent
# skip:
#
#   * A zero median yields **no candidates** for that kind. "2.0x nothing" is
#     not a measurement of anything, and every positive piece would otherwise
#     read as infinitely oversized.
#   * The kind is reported as `OversizedSkip.NO_COST_SIGNAL`, which is a
#     different answer from `OversizedSkip.NO_SAMPLE` (fewer than
#     `MIN_OVERSIZED_SAMPLE` figures). "We measured this kind and it cost
#     nothing we can see" and "we have not measured this kind" must not
#     collapse into one empty list, which is what a bare `continue` does.


def zero_cost_kind(session, world, kind: WorkKind, *, positive: int = 1):
    """Five measured-zero pieces of `kind`, plus `positive` pieces that cost.

    Five is `MIN_OVERSIZED_SAMPLE`, so the kind is over the floor and its
    median is the third of 5 + `positive` sorted figures — 0.0 while the zeros
    are the majority.
    """
    for n in range(5):
        piece_costing(session, world, f"{kind.value}-free{n}", trips=1, tokens_each=0, kind=kind)
    return [
        piece_costing(
            session, world, f"{kind.value}-paid{n}", trips=1, tokens_each=9_000, kind=kind
        )
        for n in range(positive)
    ]


def test_a_measured_zero_run_is_a_figure_of_zero_not_an_unknown(session, world):
    """The instrument before the measurement (AC7).

    If `tokens_per_cycle` answered None for a measured-zero piece, the zeros
    would never reach the sample, the median could not be 0.0, and every test
    below would be vacuously green while the division stayed reachable. This
    pins the state `run_token_usage` keeps distinct: zero tokens *measured*.
    """
    piece = piece_costing(session, world, "free", trips=1, tokens_each=0)

    assert tokens_per_cycle(session, piece.id) == 0.0


def test_oversized_candidates_does_not_raise_on_a_zero_median_kind(session, world):
    """AC7. The repro: `ZeroDivisionError` before the fix.

    `figure / kind_median` with a median of 0.0. Five measured-zero build
    pieces and one at 9,000 tokens: the median is 0.0, the threshold is 0.0,
    and the positive piece is over it — so the candidate is built, and building
    it divides by zero.
    """
    zero_cost_kind(session, world, WorkKind.BUILD)

    assert oversized_candidates(session) == []


def test_a_zero_median_kind_is_reported_as_no_cost_signal(session, world):
    """AC7. "Measured, and it cost nothing visible" is its own answer.

    Weakness this kills: a fix that is a bare `continue`. The kind then reports
    exactly what an unmeasured kind reports — an empty list — and the reader
    cannot tell a database with no runs from one whose runs all recorded zero.
    """
    zero_cost_kind(session, world, WorkKind.BUILD)

    report = oversized_report(session)

    assert report.candidates == []
    assert report.skipped[WorkKind.BUILD] is OversizedSkip.NO_COST_SIGNAL


def test_a_kind_below_the_sample_floor_is_reported_as_no_sample(session, world):
    """AC7, the other side of the same distinction.

    Weakness this kills: one reason used for both cases. Four measured pieces
    is under `MIN_OVERSIZED_SAMPLE`, and the reason is the sample, not the
    cost — these pieces cost plenty.
    """
    for n in range(MIN_OVERSIZED_SAMPLE - 1):
        piece_costing(session, world, f"thin{n}", trips=1, tokens_each=1_000)

    skipped = oversized_report(session).skipped

    assert skipped[WorkKind.BUILD] is OversizedSkip.NO_SAMPLE


def test_the_two_reasons_are_distinct_values(session, world):
    """Weakness: two enum members spelled differently and compared equal.

    A `StrEnum` whose members both carry "" — or one member aliased to the
    other — would satisfy both tests above at once.
    """
    assert OversizedSkip.NO_COST_SIGNAL is not OversizedSkip.NO_SAMPLE
    assert OversizedSkip.NO_COST_SIGNAL.value != OversizedSkip.NO_SAMPLE.value


def test_a_zero_median_kind_does_not_suppress_another_kinds_candidates(session, world):
    """AC7. Weakness this kills: a fix that returns early on the first bad kind.

    `WorkKind` is iterated in order, so a `return []` (or a raised-and-swallowed
    error around the whole loop) when build has no cost signal would also throw
    away fix's real candidate. Each kind answers for itself.
    """
    zero_cost_kind(session, world, WorkKind.BUILD)
    for n in range(5):
        piece_costing(session, world, f"fix{n}", trips=1, tokens_each=1_000, kind=WorkKind.FIX)
    fat = piece_costing(session, world, "fix-fat", trips=1, tokens_each=5_000, kind=WorkKind.FIX)

    report = oversized_report(session)

    assert [c.ticket_id for c in report.candidates] == [fat.id]
    assert report.skipped[WorkKind.BUILD] is OversizedSkip.NO_COST_SIGNAL
    assert WorkKind.FIX not in report.skipped


def test_a_zero_median_is_not_treated_as_a_median_of_one(session, world):
    """AC7. Weakness this kills: `figure / (kind_median or 1)`.

    That fudge raises nothing and reports the positive piece as 9,000x
    oversized — a number with no denominator behind it, which is exactly the
    "unknown rendered as a figure" rule this ticket exists to hold. No
    candidate is the answer; a fabricated multiple is not.
    """
    zero_cost_kind(session, world, WorkKind.BUILD, positive=2)

    report = oversized_report(session)

    assert report.candidates == []
    assert WorkKind.BUILD not in {c.kind for c in oversized_candidates(session)}


def test_oversized_candidates_is_the_reports_candidate_list(session, world):
    """Weakness: two code paths computing candidates, only one of them fixed.

    `oversized_candidates` is kept for the callers that only want the list; it
    has to be the same list, or the ZeroDivisionError survives behind the older
    name.
    """
    zero_cost_kind(session, world, WorkKind.BUILD)
    for n in range(5):
        piece_costing(session, world, f"fix{n}", trips=1, tokens_each=1_000, kind=WorkKind.FIX)
    piece_costing(session, world, "fix-fat", trips=1, tokens_each=5_000, kind=WorkKind.FIX)

    assert oversized_candidates(session) == oversized_report(session).candidates


def test_a_kind_with_a_positive_median_still_reports_candidates(session, world):
    """Weakness: a guard that skips every kind, not just the zero-median one.

    `if not kind_median` is true for a median of 0.0 and also for a median that
    a later refactor makes None; `if kind_median == 0` placed before the floor
    check would skip a kind that has a perfectly good median. This is the
    unchanged happy path, asserted beside the new one.
    """
    for n in range(5):
        piece_costing(session, world, f"normal{n}", trips=1, tokens_each=1_000)
    over = piece_costing(session, world, "over", trips=1, tokens_each=2_100)

    report = oversized_report(session)

    assert [c.ticket_id for c in report.candidates] == [over.id]
    assert report.candidates[0].kind_median == 1_000.0
    assert WorkKind.BUILD not in report.skipped


def test_the_module_docstring_states_the_zero_median_behaviour():
    """AC7. The chosen behaviour is stated where the floor's reasoning already is.

    A reader meeting `NO_COST_SIGNAL` needs the same thing the
    `MIN_OVERSIZED_SAMPLE` paragraph gives them: why this answer and not a
    number. The assertion is on the docstring, because a comment next to the
    guard is not where the next reader looks.
    """
    docstring = cycle_calibration.__doc__ or ""

    assert "MIN_OVERSIZED_SAMPLE" in docstring
    assert "no cost signal" in docstring.lower()
    assert "zero" in docstring.lower()
