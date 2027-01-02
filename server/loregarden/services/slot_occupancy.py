"""Whether an orchestration still occupies an execution slot, and on what grounds.

LIVE status is not proof of life, and neither is the 30-minute
`ORCHESTRATION_LEASE`. A person-wait whose subtree agents have all finished is
abandoned even while the leftover run is still QUEUED or RUNNING, and a RUNNING
builtin run whose driver thread stopped renews nothing for the half hour its
last stage-boundary stamp still covers (lg-carry-product-3536). Nested
unfinished work, a keep-alive or wait still held on the occupant or a
descendant that shares the slot, and the lease from the latest subtree
`finished_at` still keep the slot.

The answer is a `SlotOccupancy` rather than a bool because the sweep that acts
on it has to say *why* on a person's history rail: a lane taken back from a run
that still read RUNNING is more surprising than one taken back from a run that
finished hours ago, and the two must not be recorded as the same event.
Repair holds are the caller's: `_occupant_is_live` answers those first.
"""

from __future__ import annotations

from enum import StrEnum

from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    OrchestrationRunStatus,
    StageStatus,
    Ticket,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.runs.run_concurrency import (
    builtin_driver_absent,
    orchestration_lease_expired,
    subtree_orchestration_ids,
)
from sqlmodel import Session, col, select

LIVE_ORCHESTRATION_STATUSES = (
    OrchestrationRunStatus.QUEUED,
    OrchestrationRunStatus.RUNNING,
)


class SlotOccupancy(StrEnum):
    """Why an orchestration does or does not still hold its execution lane.

    Not a bool: `DRIVERLESS` and `FINISHED` both free the lane, and the sweep
    records them as different things because a person reading the history
    needs to tell "its work ended and the release stopped short" from "it is
    still marked running and nothing is driving it".
    """

    #: Work is still in flight under it, or something in this process vouches for it.
    LIVE = "live"
    #: Its work has ended: terminal, a person-wait with every agent settled, or
    #: quiet past `ORCHESTRATION_LEASE`.
    FINISHED = "finished"
    #: RUNNING, and no thread of this process is inside `execute` for it.
    DRIVERLESS = "driverless"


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


def orchestration_holds_slot(session: Session, run: OrchestrationRun) -> SlotOccupancy:
    """Why this QUEUED or RUNNING orchestration does or does not still hold its lane.

    The driverless clause goes in front of the lease, not inside it: the lease
    is the right question for an external harness, which renews by talking to
    the control plane and has no driver thread of ours to look for, and
    lg-carry-product-3507's repair depends on its 30 minutes. For a builtin run
    whose driver is gone, those 30 minutes are a lane nothing can reclaim.
    """
    if run.status not in LIVE_ORCHESTRATION_STATUSES:
        return SlotOccupancy.FINISHED
    if person_wait_with_terminal_agents(session, run):
        return SlotOccupancy.FINISHED
    if builtin_driver_absent(session, run):
        return SlotOccupancy.DRIVERLESS
    if orchestration_lease_expired(session, run):
        return SlotOccupancy.FINISHED
    return SlotOccupancy.LIVE
