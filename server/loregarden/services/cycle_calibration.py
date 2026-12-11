"""S/M/L calibrated to cycles, and tokens per cycle as a diagnostic that is never zero.

`lg-cycles-one-2852` AC3 and AC4.

**AC3 — the bands.** Per `WorkKind`, the three `EstimateSize` members map to the
**terciles** of that kind's finished pieces' cycle distribution, each band
reported as *that band's* median beside the number of pieces the figure rests
on. A band with fewer than `MIN_BAND_PIECES` pieces reports ``None`` and still
reports its ``n``: "no figure" and "no evidence" are different answers, and a
band that reported neither would be indistinguishable from a kind nobody has
worked. The floor is per *band*, not per kind, so a kind needs nine finished
pieces before any of its three bands carries a figure.

The floor mirrors `run_duration_stats.MIN_SAMPLES`, which is **3**. The plan
cited that constant as 5; read at source it is 3, and this module carries the
corrected number with a test pinning it so the correction cannot revert.

Band medians are asserted **non-decreasing**, not ascending: 400 of 624 live
finished pieces sit at exactly 1.0, so a degenerate distribution legitimately
puts equal values in neighbouring bands.

**AC4 — tokens per cycle.** A diagnostic, never a budget. It is ``None`` —
never ``0`` — whenever any run counted as one of the piece's attempts has no
measured usage, when the piece's cycles are 0, or when they are ``None``.
Measured, 235 of the 742 live pieces with runs (32%) have at least one
unmeasured run, so ``None`` is the common answer and not the edge case.

Its **numerator is the usage of the runs that counted as attempts**. A
discarded run's tokens are out of it, and a discarded run having no usage does
not null an otherwise complete figure. The alternative — every run's tokens
over the piece's cycles — makes a harness-failure-heavy piece read as oversized
for having failed, which answers a different question from "is this piece too
big".

A piece above `OVERSIZED_MULTIPLE` times its kind's median is an oversized
candidate, over a sample of at least `MIN_OVERSIZED_SAMPLE` pieces **that have
a figure**. Five rather than the band floor of three because of that 32%: the
sample is thinner than a piece count suggests, and counting rows would report a
candidate off three measured pieces. The multiple is carried as an
`UNFITTED_DECLARED` `CalibrationRecord`, because nothing in the data picks 2.0
over 1.5 or 3.0 — the record is what lets it be fitted later against a
measurement instead of accumulating as "this is simplified".

**A kind whose median is exactly 0.0 yields no candidates, and says why.**
`run_token_usage` keeps "nobody measured this run" and "this run measured zero"
deliberately distinct, so ``total_tokens == 0`` with ``unmeasured_runs == 0`` is
a *figure* of zero: it enters the kind's sample and can be its median. Dividing
by it raises, and the two fudges that do not raise are worse — a bare `continue`
reports the kind exactly as an unmeasured one, and `figure / (kind_median or 1)`
reports a multiple with no denominator behind it, which is the fabricated number
this whole module exists to refuse. So the kind is skipped and the reason is
carried as **no cost signal**: `OversizedSkip.NO_COST_SIGNAL` ("measured, and
it cost nothing we can see") is a different answer from `OversizedSkip.NO_SAMPLE` (fewer than
`MIN_OVERSIZED_SAMPLE` figures, the floor reasoned about above). `oversized_report`
returns both halves; `oversized_candidates` is the candidate list alone, for the
callers that only want it.

No surface renders either of these here: `lg-work-model-2859` owns the
gap-analysis screen that consumes candidates (AC12a). They are API and MCP
reads.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from loregarden.models.domain import AgentRun, Ticket, TicketState, WorkItemType, WorkKind
from loregarden.models.domain.calibration import (
    CalibrationRecord,
    FittedState,
    OversizedSkip,
)
from loregarden.models.domain.estimate_sizes import ESTIMATE_SIZES, EstimateSize
from loregarden.services.cycle_accounting import PieceCycles, cycles_for_tickets, piece_cycles
from loregarden.services.runs.run_token_usage import totals_for
from loregarden.services.stages.stage_attempts import runs_by_ticket
from sqlmodel import Session, select

#: Pieces a band needs before it reports a figure. `run_duration_stats`'s own
#: floor, read at source: a median over two pieces is not a calibration.
MIN_BAND_PIECES = 3

#: Pieces **with a tokens-per-cycle figure** a kind needs before any of them
#: can be called oversized. Above the band floor on purpose: 32% of pieces with
#: runs have an unmeasured run and drop out of this sample entirely.
MIN_OVERSIZED_SAMPLE = 5

#: Times the kind's median at which a piece becomes a candidate. Declared, not
#: fitted — see `OVERSIZED_RECORD`.
OVERSIZED_MULTIPLE = 2.0

OVERSIZED_RECORD = CalibrationRecord(
    method=(
        "tokens_per_cycle > 2.0x the median over the kind's finished pieces that have a "
        "figure, where at least 5 do"
    ),
    fitted_state=FittedState.UNFITTED_DECLARED,
    fitted_on="nothing — 2.0 was chosen, not measured; no labelled corpus of "
    "oversized pieces exists",
    measured={"not probed": True},
    version="lg-cycles-one-2852",
)


@dataclass(frozen=True, slots=True)
class CalibrationBand:
    """One tercile: its median cycles, or None, and the n it rests on."""

    size: EstimateSize
    expected_cycles: float | None
    sample_size: int


@dataclass(frozen=True)
class KindCalibration:
    """What finishing a piece of this kind has cost, in three bands."""

    kind: WorkKind
    bands: list[CalibrationBand]
    #: Finished pieces of this kind that have a cycle figure at all.
    finished_pieces: int


@dataclass(frozen=True, slots=True)
class OversizedCandidate:
    """A piece far above its kind's cost per cycle, with everything needed to judge it.

    A bare "this piece is oversized" is not actionable: the reader has to see
    the median it is being compared to, the multiple, and how many pieces that
    median rests on.
    """

    ticket_id: str
    kind: WorkKind
    tokens_per_cycle: float
    kind_median: float
    multiple: float
    sample_size: int
    calibration: CalibrationRecord = OVERSIZED_RECORD


@dataclass(frozen=True, slots=True)
class OversizedReport:
    """The candidates, and the kinds that produced none together with why.

    The second half is the point: an empty candidate list on its own cannot
    tell a database nobody has worked from one whose every run recorded zero
    tokens. A kind is absent from ``skipped`` exactly when it was compared.
    """

    candidates: list[OversizedCandidate]
    skipped: dict[WorkKind, OversizedSkip]


def _finished_pieces(session: Session, kind: WorkKind | None = None) -> list[Ticket]:
    """Pieces that were finished, which is `DONE` and not `WONT_DO`.

    A piece nobody finished is not evidence of what finishing costs: a
    `wont_do` ticket abandoned after one stage would drag every band down.
    Initiatives are excluded because they are not pieces — they bind to no
    workspace and resolve no stages.
    """
    query = select(Ticket).where(
        Ticket.state == TicketState.DONE,
        Ticket.work_item_type != WorkItemType.INITIATIVE,
    )
    if kind is not None:
        query = query.where(Ticket.kind == kind)
    return list(session.exec(query).all())


def _band_sizes(count: int) -> tuple[int, int, int]:
    """Three band sizes as equal as possible, remainder to the **lower** bands.

    So eight pieces split 3/3/2 and `len(SMALL) >= len(MEDIUM) >= len(LARGE)`.
    Arbitrary, but it has to be one of the two, and it decides which band falls
    under the floor of three.
    """
    base, remainder = divmod(count, 3)
    sizes = [base + (1 if index < remainder else 0) for index in range(3)]
    return sizes[0], sizes[1], sizes[2]


def _bands(values: list[float]) -> list[CalibrationBand]:
    ordered = sorted(values)
    bands: list[CalibrationBand] = []
    start = 0
    for size, width in zip(ESTIMATE_SIZES, _band_sizes(len(ordered)), strict=True):
        slice_ = ordered[start : start + width]
        start += width
        bands.append(
            CalibrationBand(
                size=size,
                # Each band's OWN median. One median copied into all three
                # bands would pass every "three figures, non-decreasing" check
                # while answering a different question.
                expected_cycles=median(slice_) if len(slice_) >= MIN_BAND_PIECES else None,
                sample_size=len(slice_),
            )
        )
    return bands


def calibration_for_kind(session: Session, kind: WorkKind) -> KindCalibration:
    """This kind's S/M/L expected cycles. A kind nobody has finished answers too.

    Measured: finished pieces with runs exist for build (n=561) and fix (n=93)
    only — scaffold, investigate and renovate have none — so three of the five
    kinds' real answer today is three `None` bands over a sample of zero.
    """
    measured = cycles_for_tickets(session, _finished_pieces(session, kind))
    values = [piece.cycles for piece in measured.values() if piece.cycles is not None]
    return KindCalibration(kind=kind, bands=_bands(values), finished_pieces=len(values))


def tokens_per_cycle_of(measured: PieceCycles, runs: list[AgentRun]) -> float | None:
    """Tokens per cycle for one piece, or None — never 0 — when it is unknown.

    Three ways to be unknown, and an implementation that only guarded division
    by zero would miss the third: no denominator (cycles ``None``), no trips
    (cycles 0), or an unmeasured numerator.
    """
    if not measured.cycles:
        return None
    counted = frozenset(measured.counted_run_ids)
    totals = totals_for([run for run in runs if run.id in counted])
    if totals.unmeasured_runs or totals.total_tokens is None:
        return None
    return totals.total_tokens / measured.cycles


def tokens_per_cycle(session: Session, ticket_id: str) -> float | None:
    """What one trip through this piece has cost in tokens, if that is known."""
    measured = piece_cycles(session, ticket_id)
    runs = runs_by_ticket(session, [ticket_id]).get(ticket_id, [])
    return tokens_per_cycle_of(measured, runs)


def _figures(session: Session, tickets: list[Ticket]) -> dict[str, float]:
    """Each piece's tokens-per-cycle, omitting the ones that have none.

    One grouped runs query and one batched cycle pass for the whole set, so a
    sweep over every finished piece is not a query per piece.
    """
    if not tickets:
        return {}
    measured = cycles_for_tickets(session, tickets)
    runs = runs_by_ticket(session, [ticket.id for ticket in tickets])
    figures: dict[str, float] = {}
    for ticket in tickets:
        figure = tokens_per_cycle_of(measured[ticket.id], runs.get(ticket.id, []))
        if figure is not None:
            figures[ticket.id] = figure
    return figures


def oversized_report(session: Session) -> OversizedReport:
    """Finished pieces whose cost per cycle is far above their own kind's median.

    Within the kind, always. `fix` pieces are cheaper than `build` ones, so a
    pooled median lands between them and every expensive kind reads as
    oversized while every cheap one hides.

    Each kind answers for itself: a kind with no sample, or none with a cost
    signal, is recorded in ``skipped`` and the sweep carries on, so one bad kind
    never throws away another's real candidates.

    Candidates are ordered by multiple, then ticket id, so two reports of the
    same database can be diffed without the caller sorting them.
    """
    candidates: list[OversizedCandidate] = []
    skipped: dict[WorkKind, OversizedSkip] = {}
    for kind in WorkKind:
        figures = _figures(session, _finished_pieces(session, kind))
        if len(figures) < MIN_OVERSIZED_SAMPLE:
            skipped[kind] = OversizedSkip.NO_SAMPLE
            continue
        kind_median = median(figures.values())
        if kind_median == 0:
            # Not a threshold anyone can be above: every positive piece would
            # read as infinitely oversized, and the division itself raises.
            skipped[kind] = OversizedSkip.NO_COST_SIGNAL
            continue
        threshold = OVERSIZED_MULTIPLE * kind_median
        candidates.extend(
            OversizedCandidate(
                ticket_id=ticket_id,
                kind=kind,
                tokens_per_cycle=figure,
                kind_median=kind_median,
                multiple=figure / kind_median,
                sample_size=len(figures),
            )
            # "Exceeds", so the piece exactly at the line is not over it.
            for ticket_id, figure in figures.items()
            if figure > threshold
        )
    return OversizedReport(
        candidates=sorted(candidates, key=lambda c: (-c.multiple, c.ticket_id)),
        skipped=skipped,
    )


def oversized_candidates(session: Session) -> list[OversizedCandidate]:
    """`oversized_report`'s candidate list, for a caller that wants only it.

    One code path computes candidates, so a fix here cannot survive behind the
    older name.
    """
    return oversized_report(session).candidates


def oversized_candidate_ids(session: Session) -> list[str]:
    """Just the ids, for a caller that only needs to know which pieces they are."""
    return [candidate.ticket_id for candidate in oversized_candidates(session)]


__all__ = [
    "MIN_BAND_PIECES",
    "MIN_OVERSIZED_SAMPLE",
    "OVERSIZED_MULTIPLE",
    "OVERSIZED_RECORD",
    "CalibrationBand",
    "KindCalibration",
    "OversizedCandidate",
    "OversizedReport",
    "calibration_for_kind",
    "oversized_candidate_ids",
    "oversized_candidates",
    "oversized_report",
    "tokens_per_cycle",
    "tokens_per_cycle_of",
]
