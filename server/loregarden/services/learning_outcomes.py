"""Which learnings went into which run, and how that run ended (lg-improved-memory-178).

Three jobs, one module, because they are one ledger:

1. **Link.** `record_applications` writes one `learning_applications` row per
   learning a briefing actually injected, keyed by the real `agent_runs.id` and
   the graph `node_id`. Called only from `record_briefing`, the single seam that
   already records every assembly.
2. **Copy.** `settle_runs` reads the disposition `services/observed_outcome`
   already persisted on the run and copies its rung onto that run's ungraded
   learnings. It derives nothing of its own: two derivations of one fact drift,
   and the drift surfaces as an agent the stats call rerouted whose learnings
   were credited with a clean pass. The reconcile pass calls it
   (`learning_ledger_invariants`); a run concludes without telling anyone, so
   there is no write to hang this on.
3. **Read.** `confidence_for` folds settled rows into a Beta posterior via
   `learning_confidence.score`.

The ladder itself — the four rungs, the window they are read in, and what each
one is read from — moved to `services/observed_outcome` when it stopped being
this module's private answer and became the run's own (lg-verdict-outcome-137).
There is still no self-report path, by construction: nothing in either module
reads a stage report, a verdict, or an agent's text.

A run graded Undetermined settles its learnings with no rung: the ledger stops
finding them, and they contribute nothing to any posterior, because grading
them would be a measurement nobody took.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import (
    AgentRun,
    LearningApplication,
    OutcomeRung,
    utcnow,
)
from loregarden.services.learning_confidence import (
    UNOBSERVED,
    LearningConfidence,
    Observation,
    score,
)
from loregarden.services.observed_outcome import (
    SETTLE_BATCH,
    Graded,
    Pending,
    collect_signals,
    concluded_candidates,
    derive_outcome,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Settlement:
    """Whether this run's learnings can be graded yet, and onto what.

    The flattened form of the run-level disposition, for the one caller that
    only needs the question "is there anything to copy": Undetermined collapses
    to `settled=True, rung=None`, because a learning surfaced into a run nobody
    could measure is settled and worth nothing either way. Anything that needs
    the two apart reads `observed_outcome.Disposition` instead.
    """

    settled: bool
    rung: OutcomeRung | None = None


def record_applications(
    session: Session, run: AgentRun, *, briefing_id: str, node_ids: Sequence[str]
) -> int:
    """Link each injected learning to `run`. Returns how many rows were added.

    Idempotent per (run, learning): a second assembly for the same run adds
    nothing. The caller owns the transaction.
    """
    if not node_ids:
        return 0
    existing = set(
        session.exec(
            select(LearningApplication.node_id).where(LearningApplication.run_id == run.id)
        ).all()
    )
    added = 0
    for position, node_id in enumerate(node_ids):
        if node_id in existing:
            continue
        existing.add(node_id)
        session.add(
            LearningApplication(
                run_id=run.id,
                briefing_id=briefing_id or None,
                node_id=node_id,
                workspace_id=run.workspace_id,
                ticket_id=run.ticket_id,
                stage_key=run.stage_key,
                position=position,
            )
        )
        added += 1
    return added


def derive_settlement(session: Session, run: AgentRun) -> Settlement:
    """Whether `run`'s learnings can be graded, from the one derivation there is.

    An adapter over `observed_outcome`, not a second grader: the ladder, the
    window and the signal reads all live there, and this flattens its
    disposition to what the candidate pass asks.
    """
    disposition = derive_outcome(collect_signals(session, run))
    if type(disposition) is Pending:
        return Settlement(settled=False)
    rung = disposition.rung if type(disposition) is Graded else None
    return Settlement(settled=True, rung=rung)


def _candidate_run_ids(session: Session) -> Sequence[str]:
    """Runs with ungraded learnings whose window could have closed, oldest first.

    The superset and its ordering are `observed_outcome.concluded_candidates`;
    what is this module's own is the narrowing — rows in its own ledger that
    are still ungraded.
    """
    ungraded = (
        select(LearningApplication.run_id).where(col(LearningApplication.settled_at).is_(None))
    ).distinct()
    return concluded_candidates(session, where=col(AgentRun.id).in_(ungraded))


def gradable_runs(
    session: Session, *, limit: int = SETTLE_BATCH
) -> Iterator[tuple[AgentRun, Settlement]]:
    """Concluded runs whose learnings are still ungraded, with their grade.

    `limit` counts runs yielded. A run that cannot be graded yet is passed over
    and never takes a place, so no number of them can hold back the rest.
    """
    yielded = 0
    for run_id in _candidate_run_ids(session):
        if yielded >= limit:
            return
        run = session.get(AgentRun, run_id)
        if run is None:
            continue
        settlement = derive_settlement(session, run)
        if settlement.settled:
            yielded += 1
            yield run, settlement


def settle_runs(session: Session, run_ids: Iterable[str]) -> int:
    """Copy each run's persisted rung onto its ungraded learnings.

    Returns how many runs it settled. A run the pass has not graded yet
    (`observed_outcome_at` NULL) is left alone and counted in neither direction:
    Pending is not a rung, and defaulting it to a clean pass would be a
    measurement nobody took, on the top rung. The caller owns the transaction.
    """
    settled = 0
    now = utcnow()
    for run_id in run_ids:
        run = session.get(AgentRun, run_id)
        if run is None or run.observed_outcome_at is None:
            continue
        for application in session.exec(
            select(LearningApplication)
            .where(LearningApplication.run_id == run_id)
            .where(col(LearningApplication.settled_at).is_(None))
        ).all():
            application.outcome = run.observed_outcome
            application.settled_at = now
            session.add(application)
        settled += 1
    return settled


def confidence_for(session: Session, node_ids: Sequence[str]) -> dict[str, LearningConfidence]:
    """The posterior for each node id; `UNOBSERVED` for one with no settled rung.

    Pooled across workspaces on purpose: a node id is global, and a lesson
    that holds up in one repository is evidence about it everywhere.
    """
    if not node_ids:
        return {}
    rows = session.exec(
        select(
            LearningApplication.node_id, LearningApplication.outcome, LearningApplication.created_at
        )
        .where(col(LearningApplication.node_id).in_(list(node_ids)))
        .where(col(LearningApplication.outcome).is_not(None))
    ).all()
    grouped: dict[str, list[Observation]] = {}
    for node_id, rung, surfaced_at in rows:
        grouped.setdefault(node_id, []).append(
            Observation(rung=rung, observed_at=_aware(surfaced_at))
        )
    return {
        node_id: score(grouped[node_id]) if node_id in grouped else UNOBSERVED
        for node_id in node_ids
    }


def ladder_counts(session: Session, node_id: str) -> dict[OutcomeRung, int]:
    """How many settled runs landed on each rung, for one learning."""
    counts = dict.fromkeys(OutcomeRung, 0)
    rungs = session.exec(
        select(LearningApplication.outcome)
        .where(LearningApplication.node_id == node_id)
        .where(col(LearningApplication.outcome).is_not(None))
    ).all()
    for rung in rungs:
        counts[rung] += 1
    return counts


def _aware(moment: datetime) -> datetime:
    """SQLite hands datetimes back naive; every stamp here was written in UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=utcnow().tzinfo)
