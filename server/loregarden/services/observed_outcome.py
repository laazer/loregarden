"""What the control plane observed about how a run ended (lg-verdict-outcome-137).

The four-rung ladder is not new — it has graded learnings since
lg-improved-memory-178. What is new is that it grades the **run**, and that its
answer is persisted where anything can read it, rather than being the memory
layer's private derivation inside `learning_outcomes`.

Three things live here, and the seam between them is the point:

1. `collect_signals(session, run)` is the **only** database reader. It gathers
   the run's status, the rungs its recorded signals point at, whether its stage
   window has closed, whether its ticket has finished, and whether there is
   anything to measure at all.
2. `derive_outcome(signals)` is **pure**. Every rung and both Undetermined
   reasons are reachable from a hand-built `ObservedSignals` with no database,
   which is what makes the ladder testable at all.
3. `settle_observed_outcomes(session, limit=)` is the pass: it selects
   candidates in SQL, derives, and stamps the disposition onto the run.

The disposition is a closed three-member set — `Pending | Graded(rung) |
Undetermined(reason)`. It replaces `Settlement(settled=True, rung=None)`, which
two call sites returned for two different facts: a cancelled run nobody could
measure, and a terminal failure nothing recorded explains. A reader could not
tell them apart, and the second is the population worth reporting.

The ladder, and where each rung is read from. The window is the run's own
stage: from the run's start (inclusive) until the next run of the same stage on
the same ticket starts (exclusive), or open while there is none.

- ``blocked`` — an `ORCHESTRATOR_DECISION` event, `classified_block`, for this
  stage. Every path that leaves a ticket blocked goes through `settle_block` →
  `record_block`, which emits it.
- ``rerouted`` — a rework-feedback artifact targeting this stage (a reviewer
  sent the work back) or a transition-gate-failure artifact for it (the gate
  sent it back to its agent). Both are the durable ledgers the reroute caps
  count, so this counts exactly what the caps count. A failed run whose stage
  re-ran with neither is a retry, and is also graded ``rerouted``.
- ``passed_after_autofix`` — a `GATE_EVALUATED` event for this stage, passed,
  with a fix tier in `_AUTOFIX_TIERS`. Both `MECHANICAL` and `AGENT` count: a
  gate that needed a fix before it passed did not pass cleanly, whoever applied
  it. Matching only `MECHANICAL` graded 39 live AGENT rows a clean pass.
- ``clean_pass`` — the run succeeded and none of the above appeared.

**This module reads no stage report and no verdict, by construction.**
`services/stage_verdict` answers a routing-time question from live signals
including the agent's own self-report; this one answers a retrospective
question from what the control plane recorded. Conflating them would put
self-report back inside the observed grade, which is the whole defect. A test
asserts the import is absent rather than trusting this paragraph.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    DomainEvent,
    EventType,
    GateFixTier,
    GateOutcome,
    OrchestratorDecision,
    OutcomeRung,
    RunStatus,
    Ticket,
    TicketState,
    UndeterminedReason,
    utcnow,
)
from loregarden.services.rework_feedback import (
    REWORK_FEEDBACK_KIND,
    rework_feedback_artifact_title,
)
from loregarden.services.stage_retry_budget import gate_failure_artifact_title
from pydantic import BaseModel, ValidationError
from sqlalchemy import exists, or_
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

TERMINAL_RUNS = (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED)
FINISHED_TICKETS = (TicketState.DONE, TicketState.WONT_DO)
#: Fix tiers that mean the gate needed fixing before it passed. `AGENT` belongs
#: here with `MECHANICAL`: its own docstring calls it a fix before the pass, and
#: leaving it out sent a passed/AGENT gate to the TOP rung.
_AUTOFIX_TIERS = frozenset({GateFixTier.MECHANICAL, GateFixTier.AGENT})
#: Worst last. `derive_outcome` picks the worst rung a run earned.
_RUNG_ORDER = list(OutcomeRung)
#: Runs graded per pass. It bounds runs *graded*, never runs looked at: the
#: bound this replaced took the oldest 200 unsettled rows, and once all 200
#: belonged to runs that could not be graded yet, nothing was ever graded again
#: (2026-10-03 to 2026-11-23, 8,853 gradable rows waiting behind them).
SETTLE_BATCH = 200


class _SignalPayload(BaseModel):
    """The fields of a gate or decision event payload this module reads."""

    stage_key: str = ""
    outcome: str = ""
    fix_tier: str = ""
    decision: str = ""


@dataclass(frozen=True, slots=True)
class ObservedSignals:
    """Everything `derive_outcome` is allowed to know, and nothing else.

    `measurable` is False when there is no window to read against at all — the
    run never started, or belongs to no ticket. It is produced here rather than
    folded into `status` because a run can be terminal and still unmeasurable.
    """

    status: RunStatus
    rungs: frozenset[OutcomeRung]
    window_closed: bool
    ticket_finished: bool
    measurable: bool


@dataclass(frozen=True, slots=True)
class Pending:
    """Not decided yet, and still decidable later. Not a rung, and not a reason."""


@dataclass(frozen=True, slots=True)
class Graded:
    """The run earned a rung. `rung` is never None — see `__post_init__`."""

    rung: OutcomeRung

    def __post_init__(self) -> None:
        # Refused at construction, not discovered three modules later by a
        # reader calling `.value` on it. `Graded(rung=None)` meaning "settled,
        # nothing to say" is the null rung this contract exists to end, and the
        # two enums are persisted as strings one column apart, so a swapped
        # assignment is a plausible slip. `OutcomeRung(...)` raises ValueError
        # for anything that is not one of the four values.
        OutcomeRung(self.rung)


@dataclass(frozen=True, slots=True)
class Undetermined:
    """Graded, and found undeterminable: a reason, never a null rung."""

    reason: UndeterminedReason

    def __post_init__(self) -> None:
        UndeterminedReason(self.reason)


#: The closed disposition set. A fourth member is how "settled with no rung"
#: came to mean two different facts; add one only with a reader that needs it.
Disposition = Pending | Graded | Undetermined


def derive_outcome(signals: ObservedSignals) -> Disposition:
    """Grade one run from its signals. Pure, total, and idempotent.

    Order matters and is load-bearing:

    - a run that is not terminal is Pending whatever else is true of it;
    - an unmeasurable or cancelled run is Undetermined, because grading it
      would be a measurement nobody took;
    - a recorded block outranks everything, including the window gate, so a
      run blocked at its own stage is graded even while its window is open;
    - a FAILED run whose stage re-ran is `rerouted` with no artifact and no
      event at all — the reroute is inferred from the stage having run again,
      and 711 of 7,334 live finished runs rest on this branch;
    - a terminal non-success with nothing recorded and no later signal possible
      is `no_signal_in_window`, never a clean pass.
    """
    if signals.status not in TERMINAL_RUNS:
        return Pending()
    if signals.status is RunStatus.CANCELLED or not signals.measurable:
        return Undetermined(reason=UndeterminedReason.NOTHING_TO_MEASURE)
    found = set(signals.rungs)
    if OutcomeRung.BLOCKED in found:
        return Graded(rung=OutcomeRung.BLOCKED)
    if not signals.window_closed and not signals.ticket_finished:
        return Pending()
    if signals.status is RunStatus.FAILED and signals.window_closed:
        found.add(OutcomeRung.REROUTED)
    if found:
        return Graded(rung=max(found, key=_RUNG_ORDER.index))
    if signals.status is RunStatus.SUCCEEDED:
        return Graded(rung=OutcomeRung.CLEAN_PASS)
    return Undetermined(reason=UndeterminedReason.NO_SIGNAL_IN_WINDOW)


def collect_signals(session: Session, run: AgentRun) -> ObservedSignals:
    """Read everything `derive_outcome` needs for `run`. The only reader here.

    An unmeasurable run costs no signal queries: there is no window to read.
    """
    measurable = run.started_at is not None and run.ticket_id is not None
    if not measurable:
        return ObservedSignals(
            status=run.status,
            rungs=frozenset(),
            window_closed=False,
            ticket_finished=False,
            measurable=False,
        )
    end = _stage_window_end(session, run)
    ticket = session.get(Ticket, run.ticket_id)
    return ObservedSignals(
        status=run.status,
        rungs=_signals(session, run, run.started_at, end),
        window_closed=end is not None,
        ticket_finished=ticket is not None and ticket.state in FINISHED_TICKETS,
        measurable=True,
    )


def settle_observed_outcomes(session: Session, *, limit: int = SETTLE_BATCH) -> int:
    """Grade ungraded runs, and return how many were graded. Caller owns the commit.

    `limit` bounds runs *graded*: a candidate the SQL superset admits but the
    derivation finds Pending is put back unstamped, so no number of them can
    hold back the rest. Stamping one would remove it from the candidate set
    forever while still ungraded, which is the starvation this bound replaced,
    written by the grader instead of by the bound.

    A run is stamped with exactly one half of its disposition — a rung or a
    reason, never both — because the row can hold a state the type cannot.
    """
    if limit <= 0:
        return 0
    graded = 0
    now = utcnow()
    for run_id in concluded_candidates(session, where=col(AgentRun.observed_outcome_at).is_(None)):
        if graded >= limit:
            break
        run = session.get(AgentRun, run_id)
        if run is None:
            continue
        disposition = derive_outcome(collect_signals(session, run))
        if type(disposition) is Pending:
            continue
        run.observed_outcome = disposition.rung if type(disposition) is Graded else None
        run.observed_undetermined = (
            disposition.reason if type(disposition) is Undetermined else None
        )
        run.observed_outcome_at = now
        session.add(run)
        graded += 1
    return graded


def concluded_candidates(session: Session, *, where) -> Sequence[str]:
    """Terminal runs whose window could have closed, narrowed by `where`, oldest first.

    A SQL superset of what `derive_outcome` grades — it has to be, or every
    pass costs a query per run. The block clause matches any `CLASSIFIED_BLOCK`
    on the ticket, blind to its stage, so a run blocked at another stage is
    admitted here and then found Pending; `settle_observed_outcomes` puts it
    back.

    `where` is what the caller is still waiting on, and it is the only
    difference between the two passes that read this: the run-level grade
    selects on `observed_outcome_at IS NULL` (never on the rung — an
    Undetermined run has a NULL rung and must not be re-graded forever, and a
    run carrying no learnings must be graded all the same, S5), while the
    learning ledger selects on its own ungraded rows.
    """
    later = aliased(AgentRun)
    reran = exists().where(
        later.ticket_id == AgentRun.ticket_id,
        later.stage_key == AgentRun.stage_key,
        later.id != AgentRun.id,
        later.started_at > AgentRun.started_at,
    )
    blocked = exists().where(
        col(DomainEvent.ticket_id) == AgentRun.ticket_id,
        col(DomainEvent.type) == EventType.ORCHESTRATOR_DECISION,
        col(DomainEvent.created_at) >= AgentRun.started_at,
        col(DomainEvent.payload_json).contains(OrchestratorDecision.CLASSIFIED_BLOCK.value),
    )
    return session.exec(
        select(AgentRun.id)
        .join(Ticket, col(Ticket.id) == AgentRun.ticket_id, isouter=True)
        .where(where)
        .where(col(AgentRun.status).in_(TERMINAL_RUNS))
        .where(
            or_(
                AgentRun.status == RunStatus.CANCELLED,
                col(AgentRun.started_at).is_(None),
                col(AgentRun.ticket_id).is_(None),
                col(Ticket.state).in_(FINISHED_TICKETS),
                reran,
                blocked,
            )
        )
        .order_by(col(AgentRun.created_at), col(AgentRun.id))
    ).all()


def _payloads(events: Iterable[DomainEvent]) -> list[_SignalPayload]:
    parsed: list[_SignalPayload] = []
    for event in events:
        try:
            parsed.append(_SignalPayload.model_validate_json(event.payload_json or "{}"))
        except ValidationError:
            # A malformed payload is not evidence of anything; say so and skip it.
            logger.warning("observed outcome: unreadable payload on event %s", event.id)
    return parsed


def _stage_window_end(session: Session, run: AgentRun) -> datetime | None:
    """When the next run of this stage on this ticket started, if one has."""
    return session.exec(
        select(AgentRun.started_at)
        .where(AgentRun.ticket_id == run.ticket_id)
        .where(AgentRun.stage_key == run.stage_key)
        .where(AgentRun.id != run.id)
        .where(col(AgentRun.started_at).is_not(None))
        .where(col(AgentRun.started_at) > run.started_at)
        .order_by(col(AgentRun.started_at))
    ).first()


def _in_window(column, start: datetime, end: datetime | None):
    """`[start, end)` — inclusive at the run's start, exclusive at the rerun's.

    A signal written at the instant the stage re-ran belongs to the rerun; a
    `<=` here counts one event against two runs.
    """
    clauses = [column >= start]
    if end is not None:
        clauses.append(column < end)
    return clauses


def _signals(
    session: Session, run: AgentRun, start: datetime, end: datetime | None
) -> frozenset[OutcomeRung]:
    """Every rung the recorded signals in this run's window point at."""
    found: set[OutcomeRung] = set()
    events = session.exec(
        select(DomainEvent)
        .where(DomainEvent.ticket_id == run.ticket_id)
        .where(
            col(DomainEvent.type).in_([EventType.GATE_EVALUATED, EventType.ORCHESTRATOR_DECISION])
        )
        .where(*_in_window(DomainEvent.created_at, start, end))
    ).all()
    for payload in _payloads(events):
        if payload.stage_key != run.stage_key:
            continue
        if payload.decision == OrchestratorDecision.CLASSIFIED_BLOCK:
            found.add(OutcomeRung.BLOCKED)
        elif payload.outcome == GateOutcome.PASSED and payload.fix_tier in _AUTOFIX_TIERS:
            found.add(OutcomeRung.PASSED_AFTER_AUTOFIX)
    reroute_ledger = session.exec(
        select(Artifact.id)
        .where(Artifact.ticket_id == run.ticket_id)
        .where(
            (
                (Artifact.kind == REWORK_FEEDBACK_KIND)
                & (Artifact.title == rework_feedback_artifact_title(run.stage_key))
            )
            | (
                (Artifact.kind == ArtifactKind.ERROR)
                & (Artifact.title == gate_failure_artifact_title(run.stage_key))
            )
        )
        .where(*_in_window(Artifact.created_at, start, end))
    ).first()
    if reroute_ledger is not None:
        found.add(OutcomeRung.REROUTED)
    return frozenset(found)
