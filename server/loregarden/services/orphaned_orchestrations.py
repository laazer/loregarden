"""Invariant: no orchestration outlives its driver (lg-work-model-2853's restart).

A builtin orchestration is driven by a thread in the server process that
claimed it, and a restart kills that thread. Startup recovery fails and resumes
such a run, except when an agent under it survived the restart: the reaper
spares it, `run_resupervise` adopts the agent and settles its stage when it
exits, and then nothing drives the next stage. orch_33e493 sat RUNNING for half
an hour with its review done and its gate next, until the lease sweep failed it
and left the ticket for a person to restart.

So an orchestration that no driver in this process has renewed since boot, with
no agent working under it and nothing finished under it for a short grace, is
an orphan. Its ticket is queued first in its lane to carry on from the stage it
reached (the reload-yield continuation, on the run's own terms), unless it has
closed or blocked meanwhile, which the run's record then says.

EXPECTED, not DEFECT: every restart with an agent mid-stage enters this state
legitimately, and repairing it is the guard.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, timedelta

from loregarden.core.process_boot import booted_at
from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    InvariantReentry,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.reload_yield import Continuation, queue_continuation
from loregarden.services.runs.run_concurrency import (
    ACTIVE_ORCHESTRATION_STATUSES,
    orchestration_lease_expired,
    subtree_orchestration_ids,
)
from loregarden.services.runs.run_interruption import blocked_by_interruption
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How long after its last agent finished an orchestration must stay silent. A
#: live driver renews the moment a stage's work returns (`_settle_finished_stage`),
#: so this only waits out a driver in another process that is about to.
DRIVER_GRACE = timedelta(minutes=2)

ORPHAN_CONTINUE_MESSAGE = (
    "Its driver stopped with a server restart while an agent finished the stage; "
    "the ticket is queued to continue"
)


def _driverless(session: Session, run: OrchestrationRun) -> bool:
    """Whether nothing in this process drives `run`, and nothing elsewhere has spoken."""
    boot = booted_at()
    if boot is None:
        return False
    if run.driver is not OrchestrationDriver.BUILTIN_AUTOPILOT or run.external_harness:
        return False
    if run.cancel_requested_at is not None:
        return False
    renewed = run.last_seen_at or run.started_at or run.created_at
    if as_utc(renewed) >= as_utc(boot):
        return False
    return orchestration_lease_expired(session, run, lease=DRIVER_GRACE)


def _orphans(session: Session) -> list[OrchestrationRun]:
    active = session.exec(
        select(OrchestrationRun).where(
            col(OrchestrationRun.status).in_(ACTIVE_ORCHESTRATION_STATUSES)
        )
    ).all()
    return [run for run in active if _driverless(session, run)]


def _roots(session: Session, orphans: list[OrchestrationRun]) -> list[OrchestrationRun]:
    """The orphans no other orphan sits above: a parent's driver re-runs its children."""
    nested: set[str] = set()
    for run in orphans:
        nested.update(subtree_orchestration_ids(session, run))
    return [run for run in orphans if run.id not in nested]


def orphaned_orchestrations(session: Session) -> list[Violation]:
    """Entered when the driver died, which is at the latest the boot that found it."""
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=booted_at(),
            detail=(
                f"{run.run_code} is {run.status.value} with no driver since the server "
                f"restarted (last renewed {run.last_seen_at or run.started_at})"
            ),
        )
        for run in _roots(session, _orphans(session))
    ]


def _driver_would_stop(ticket: Ticket) -> bool:
    """What `BuiltinOrchestrator._should_stop_orchestration` reads, plus a park."""
    if ticket.state in CLOSED_TICKET_STATES or ticket.state is TicketState.PARKED:
        return True
    return ticket.state is TicketState.BLOCKED and not blocked_by_interruption(ticket)


def _settle(
    session: Session, callbacks: OrchestrationCallbackService, run: OrchestrationRun
) -> bool:
    """Close `run`, queueing its ticket to continue when there is a stage left to run.

    True when the ticket was queued. Mirrors the reload yield: queue first, so
    the lane this run holds is the lane the continuation waits first in, then
    finish the run, which releases that lane. A run whose ticket closed or
    blocked meanwhile is finished without a continuation, and
    `complete_orchestration` records a blocked one as blocked.
    """
    ticket = session.get(Ticket, run.ticket_id)
    if ticket is None:
        return False
    stops = _driver_would_stop(ticket)
    if not stops:
        queue_continuation(session, run, ticket, Continuation(nested=False, max_stages=None))
    callbacks.complete_orchestration(
        run, ticket, status=OrchestrationRunStatus.SUCCEEDED, message=ORPHAN_CONTINUE_MESSAGE
    )
    return not stops


def continue_orphaned_orchestrations(session: Session, violations: Sequence[Violation]) -> int:
    """Settle each orphan root (and the orphans beneath it) and queue its ticket."""
    wanted = {v.subject_id for v in violations}
    orphans = _orphans(session)
    by_id = {run.id: run for run in orphans}
    callbacks = OrchestrationCallbackService(session)
    continued: list[str] = []
    settled = 0
    for root in _roots(session, orphans):
        if root.id not in wanted:
            continue
        for child_id in subtree_orchestration_ids(session, root):
            child = by_id.get(child_id)
            child_ticket = session.get(Ticket, child.ticket_id) if child else None
            if child is not None and child_ticket is not None:
                callbacks.complete_orchestration(
                    child,
                    child_ticket,
                    status=OrchestrationRunStatus.SUCCEEDED,
                    message=ORPHAN_CONTINUE_MESSAGE,
                )
        settled += 1
        if _settle(session, callbacks, root):
            continued.append(root.run_code)
    if continued:
        logger.warning(
            "Queued %d ticket(s) to continue after their driver died in a restart: %s",
            len(continued),
            ", ".join(continued),
        )
    return settled


ORCHESTRATIONS_OUTLIVE_NO_DRIVER = Invariant(
    name="orchestrations_outlive_no_driver",
    ticket="lg-work-model-2853",
    statement=(
        "no builtin orchestration stays active once its driver died in a restart and "
        "nothing runs under it"
    ),
    detect=orphaned_orchestrations,
    repair=continue_orphaned_orchestrations,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 4),
    expected_because=(
        "a restart kills every builtin driver thread; one whose agent survived is spared "
        "at boot, and its stage settles after the driver is gone"
    ),
)
