"""How each agent has fared across its runs: Agent Studio's index.

One grouped query over `agent_runs`, so the cost is one scan however many
agents there are — which is why the rung is persisted on the run rather than
derived on read. A per-agent derivation is invisible at 34 agents and is the
whole cost at 340.

The rate is the **not-clean share of the runs the control plane graded**, read
from `agent_runs.observed_outcome` (`services/observed_outcome` writes it). Not
`failed / runs` over `RunStatus`, which was two levels, undamped, and a second
oracle beside the four-rung one. `AgentRunStats.failed` is gone with it;
posture is internal, so both client consumers moved in the same change.

Three populations, and keeping them apart is the point:

- **graded** — a finished run carrying a rung. The posterior's denominator.
- **ungraded** — a finished run carrying none, whether nobody has graded it
  yet or the pass graded it and found it undeterminable. Shown beside the run
  count, never folded in: a NULL rung sums as zero not-clean, so counting
  these as graded is a clean pass by arithmetic (1,180 of 14,533 live rows).
- **unfinished** — in no count at all. A run still going has not failed yet.

`worst_stage` deliberately stays on `RunStatus`: re-basing it on the rung is
sibling lg-verdict-outcome-3009, and dropping it here would remove the
per-stage answer the index already gives.
"""

from datetime import datetime
from typing import Any

from loregarden.models.domain import AgentRun, OutcomeRung, RunStatus
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.beta_interval import credible_interval
from pydantic import BaseModel
from sqlalchemy import case, func
from sqlmodel import Session, col, select

#: The three rungs that are not a clean pass, worst first. The dominant-rung
#: column names where an agent goes wrong, so a tie goes to the worse rung —
#: a block needed a person, a reroute did not.
NOT_CLEAN_RUNGS = (OutcomeRung.BLOCKED, OutcomeRung.REROUTED, OutcomeRung.PASSED_AFTER_AUTOFIX)


class AgentRunStats(BaseModel):
    agent_id: str
    #: Finished runs: succeeded, failed or cancelled.
    runs: int
    #: Finished runs carrying an observed rung, and finished runs carrying none.
    #: `graded + ungraded == runs`, always.
    graded: int
    ungraded: int
    #: Graded runs on one of the three rungs other than `clean_pass`.
    not_clean: int
    #: `not_clean / graded`, or None with nothing graded — never 0.0, because
    #: "nothing measured" and "measured, nothing wrong" are different answers.
    observed_rate: float | None = None
    #: The exact 2.5th and 97.5th quantiles of `Beta(not_clean + .5, clean + .5)`.
    #: None with nothing graded. Ranking and the alert read the LOWER bound: the
    #: mean puts a zero-failure one-run agent at 25% and cries wolf.
    lower_bound: float | None = None
    upper_bound: float | None = None
    #: The commonest non-clean rung and its count; None and 0 with none. A clean
    #: pass is never named here — it would print on nearly every row.
    dominant_rung: OutcomeRung | None = None
    dominant_rung_count: int = 0
    #: When its latest run of any status was created (naive UTC, as stored).
    last_run_at: datetime | None
    #: The stage where it failed most, and how often; None and 0 with no failure.
    #: A tie goes to the stage named first, so the answer is stable.
    worst_stage: str | None = None
    worst_stage_failed: int = 0


def agent_run_stats(session: Session) -> list[AgentRunStats]:
    """Every agent id that has run, finished or not. Runs with no agent id are left out."""
    finished = col(AgentRun.status).in_(TERMINAL_RUN_STATUSES)
    # agent id, finished runs, one conditional sum per rung, latest run. Built
    # as a list because the rung columns are generated from the enum: the
    # posterior must not query per agent, so every tally is in this one scan.
    columns: list[Any] = [
        AgentRun.agent_id,
        func.sum(case((finished, 1), else_=0)),
        *(_rung_count(finished, rung) for rung in OutcomeRung),
        func.max(AgentRun.created_at),
    ]
    stmt = select(*columns).where(col(AgentRun.agent_id) != "").group_by(AgentRun.agent_id)
    worst = _worst_stages(session)
    return [
        _row(
            agent_id,
            runs or 0,
            {rung: count or 0 for rung, count in zip(OutcomeRung, rungs, strict=True)},
            last,
            worst.get(agent_id),
        )
        for agent_id, runs, *rungs, last in session.exec(stmt).all()
    ]


def _rung_count(finished, rung: OutcomeRung):
    """Finished runs graded `rung`, as a conditional sum in the one grouped scan."""
    return func.sum(case((finished & (col(AgentRun.observed_outcome) == rung), 1), else_=0))


def _row(
    agent_id: str,
    runs: int,
    by_rung: dict[OutcomeRung, int],
    last: datetime | None,
    worst: tuple[str, int] | None,
) -> AgentRunStats:
    """One agent's posterior and counts, from its per-rung tallies."""
    graded = sum(by_rung.values())
    not_clean = sum(by_rung[rung] for rung in NOT_CLEAN_RUNGS)
    dominant = max(NOT_CLEAN_RUNGS, key=lambda rung: (by_rung[rung], -NOT_CLEAN_RUNGS.index(rung)))
    bounds = credible_interval(not_clean, graded - not_clean) if graded else (None, None)
    return AgentRunStats(
        agent_id=agent_id,
        runs=runs,
        graded=graded,
        ungraded=runs - graded,
        not_clean=not_clean,
        observed_rate=not_clean / graded if graded else None,
        lower_bound=bounds[0],
        upper_bound=bounds[1],
        dominant_rung=dominant if by_rung[dominant] else None,
        dominant_rung_count=by_rung[dominant],
        last_run_at=last,
        worst_stage=worst[0] if worst else None,
        worst_stage_failed=worst[1] if worst else 0,
    )


def _worst_stages(session: Session) -> dict[str, tuple[str, int]]:
    """Each agent's most-failed stage. One more grouped scan; agents x stages rows."""
    stmt = (
        select(AgentRun.agent_id, AgentRun.stage_key, func.count())
        .where(col(AgentRun.agent_id) != "", col(AgentRun.status) == RunStatus.FAILED)
        .group_by(AgentRun.agent_id, AgentRun.stage_key)
        .order_by(AgentRun.agent_id, func.count().desc(), AgentRun.stage_key)
    )
    worst: dict[str, tuple[str, int]] = {}
    for agent_id, stage_key, count in session.exec(stmt).all():
        worst.setdefault(agent_id, (stage_key, count))
    return worst
