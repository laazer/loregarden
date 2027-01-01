"""Whether an orchestration still occupies an execution slot.

LIVE status is not proof of life. A person-wait whose subtree agents have all
finished is abandoned even while the leftover run is still QUEUED or RUNNING.
Nested unfinished work, a keep-alive or wait still held on the occupant or a
descendant that shares the slot, and the lease from the latest subtree
`finished_at` still keep the slot.
Repair holds are the caller's: `_occupant_is_live` answers those first.
"""

from __future__ import annotations

from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    OrchestrationRunStatus,
    StageStatus,
    Ticket,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.runs.run_concurrency import (
    orchestration_lease_expired,
    subtree_orchestration_ids,
)
from sqlmodel import Session, col, select

LIVE_ORCHESTRATION_STATUSES = (
    OrchestrationRunStatus.QUEUED,
    OrchestrationRunStatus.RUNNING,
)


def unfinished_subtree_agent(session: Session, run: OrchestrationRun) -> bool:
    """True when any agent under this orchestration's ticket subtree is unfinished."""
    orchestration_ids = [run.id, *subtree_orchestration_ids(session, run)]
    live = session.exec(
        select(AgentRun.id)
        .where(col(AgentRun.orchestration_run_id).in_(orchestration_ids))
        .where(col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES))
    ).first()
    return live is not None


def person_wait_with_terminal_agents(session: Session, run: OrchestrationRun) -> bool:
    """AWAITING, every subtree agent terminal, leftover orchestration still live."""
    if run.status not in LIVE_ORCHESTRATION_STATUSES:
        return False
    ticket = session.get(Ticket, run.ticket_id)
    if ticket is None or ticket.workflow_stage_status != StageStatus.AWAITING:
        return False
    return not unfinished_subtree_agent(session, run)


def orchestration_holds_slot(session: Session, run: OrchestrationRun) -> bool:
    """Whether this QUEUED or RUNNING orchestration still has live occupancy."""
    if run.status not in LIVE_ORCHESTRATION_STATUSES:
        return False
    if person_wait_with_terminal_agents(session, run):
        return False
    return not orchestration_lease_expired(session, run)
