"""Close a leftover person-wait orchestration so resume can start.

`queue_lanes` cannot import `orchestration_callbacks`: that module already
releases lanes through `QueueLaneService`. The closer is installed on import,
the same way `queue_dispatch` installs the lane dispatcher.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import (
    AgentSlot,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    QueuePosition,
    Ticket,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.queue_lanes import set_person_wait_closer
from loregarden.services.slot_occupancy import (
    LIVE_ORCHESTRATION_STATUSES,
    person_wait_with_terminal_agents,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _held_orchestration_ids(session: Session) -> set[str]:
    occupied = session.exec(select(AgentSlot).where(AgentSlot.is_available == False)).all()  # noqa: E712
    orchestration_ids = {slot.current_orchestration_run_id for slot in occupied} - {None}
    if not orchestration_ids:
        return set()
    holds = session.exec(
        select(QueuedRun.orchestration_run_id)
        .where(QueuedRun.status == QueuePosition.REPAIRING)
        .where(col(QueuedRun.orchestration_run_id).in_(orchestration_ids))
    ).all()
    return {run_id for run_id in holds if run_id}


def close_abandoned_person_waits(session: Session) -> int:
    """Complete leftover person-wait runs SUCCEEDED (BLOCKED if the ticket is).

    A repair hold still owns the lane, so those leftovers stay RUNNING. A
    second complete from a live `_pause_orchestration` is harmless: the run is
    already terminal and the release is keyed by orchestration id.
    """
    held = _held_orchestration_ids(session)
    callbacks = OrchestrationCallbackService(session)
    closed = 0
    runs = session.exec(
        select(OrchestrationRun).where(
            col(OrchestrationRun.status).in_(LIVE_ORCHESTRATION_STATUSES)
        )
    ).all()
    for run in runs:
        if run.id in held:
            continue
        if not person_wait_with_terminal_agents(session, run):
            continue
        ticket = session.get(Ticket, run.ticket_id)
        if ticket is None:
            logger.warning(
                "Person-wait orchestration %s names ticket %s, which is gone; leaving it",
                run.run_code,
                run.ticket_id,
            )
            continue
        logger.info(
            "Closing leftover person-wait orchestration %s on %s so resume can start",
            run.run_code,
            ticket.external_id or ticket.id,
        )
        callbacks.complete_orchestration(run, ticket, status=OrchestrationRunStatus.SUCCEEDED)
        closed += 1
    return closed


set_person_wait_closer(close_abandoned_person_waits)
