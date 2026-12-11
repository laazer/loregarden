"""A stage reading RUNNING has something live behind it.

RUNNING is the one stage status that says "an agent is on this now". Something
has to back that claim: an agent run that is queued, running or paused for a
permission; a live orchestration, which owns its stage between runs; or an open
fan-out group, whose attempts own it together. A stage that reads RUNNING with
none of these behind it looks alive, but nothing will ever move it
(blob-core-absorption-147, lg-tickets-reach-2975).

`stranded_running_tickets` is the single reading of that rule.
`run_service.settle_stranded_stages` repairs the state with it, and the
`running_stages_have_a_live_run` invariant detects it with the same reading, so
the two can never disagree about what counts as stranded. `refuse_unrun_running`
guards the one writer that sets RUNNING from a status it was handed (the manual
edit) rather than one it derived from starting a run.
"""

from __future__ import annotations

from collections.abc import Iterable

from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    StageFanoutGroup,
    StageFanoutOutcome,
    StageStatus,
    Ticket,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.runs.run_concurrency import ACTIVE_ORCHESTRATION_STATUSES
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar


def _backing_queries(
    ticket_id: str | None = None,
) -> list[SelectOfScalar[str] | SelectOfScalar[str | None]]:
    """Selects of the ticket ids with something live behind their stage."""
    live_runs = select(col(AgentRun.ticket_id)).where(
        # Run statuses that count as a run behind a stage. QUEUED counts: a stage
        # legitimately reads RUNNING while its run waits in the queue.
        col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES)
    )
    # A live orchestration owns its stage even between runs: `complete_run`
    # commits a run's terminal status before it advances the ticket, and the next
    # stage reads RUNNING before its run exists (lg-workflow-integrity-802).
    drives = select(col(OrchestrationRun.ticket_id)).where(
        col(OrchestrationRun.status).in_(ACTIVE_ORCHESTRATION_STATUSES)
    )
    # A fan-out marks its stage RUNNING with no single run owning it, until the
    # group is promoted or declined (`stage_fanout_service.launch_fanout`).
    fanouts = select(col(StageFanoutGroup.ticket_id)).where(
        StageFanoutGroup.outcome == StageFanoutOutcome.PENDING
    )
    if ticket_id is None:
        return [live_runs, drives, fanouts]
    return [
        live_runs.where(AgentRun.ticket_id == ticket_id),
        drives.where(OrchestrationRun.ticket_id == ticket_id),
        fanouts.where(StageFanoutGroup.ticket_id == ticket_id),
    ]


def stranded_running_tickets(
    session: Session, *, ticket_ids: Iterable[str] | None = None
) -> list[Ticket]:
    """Tickets whose cursor stage reads RUNNING with nothing live behind it."""
    query = select(Ticket).where(Ticket.workflow_stage_status == StageStatus.RUNNING)
    for backed in _backing_queries():
        query = query.where(col(Ticket.id).not_in(backed))
    if ticket_ids is not None:
        query = query.where(col(Ticket.id).in_(list(ticket_ids)))
    return list(session.exec(query).all())


def has_live_backing(session: Session, ticket_id: str) -> bool:
    """Whether something live (a run, a drive, an open fan-out) backs this ticket's stage."""
    return any(session.exec(backed).first() for backed in _backing_queries(ticket_id))


def refuse_unrun_running(session: Session, ticket: Ticket, stage_keys: Iterable[str]) -> None:
    """Raise ``ValueError`` if a stage would be set RUNNING with nothing live behind it.

    For writers that set a status they were handed. A stage reaches RUNNING by
    starting a run on it (`start_run`, `begin_external_stage`), never by naming
    the status.
    """
    keys = sorted(set(stage_keys))
    if not keys or has_live_backing(session, ticket.id):
        return
    raise ValueError(
        f"Stage(s) {', '.join(keys)} cannot be set to running: no agent run or orchestration "
        "is behind the ticket, so nothing would ever move it. Start the stage "
        "(loregarden_start_stage) to run it, or choose pending, blocked or done."
    )
