"""Invariant: no builtin orchestration outlives its driver.

A builtin orchestration is driven by a thread inside
`BuiltinOrchestrator.execute`. When that thread stops without finishing the
run, the row stays RUNNING, holds the execution lane it was admitted into, and
nothing dispatches the stage it reached.

Two ways in, and they are asked differently because the driver registry can
only answer about a driver that started:

* **RUNNING** — `run_concurrency.builtin_driver_absent` asks the fact: is a
  thread of this process inside `execute` for this run id. That covers a driver
  that stopped inside a living server, which is lg-carry-product-3536:
  orch_e5a94e sat RUNNING for 21m41s on 2026-12-25 holding lane 4, its last
  agent run long since SUCCEEDED, its ticket parked PENDING on the terminal
  stage with the landing still owed.
* **QUEUED** — a claim whose driver never entered `execute`, so the registry is
  silent about it by design. For a claim the question really is "did the
  process that made it die", and `booted_at()` is the right fact
  (lg-work-model-2853: orch_33e493, whose agents survived a restart, was spared
  at boot and then had no driver for the gate that followed).

Either way: with no agent working under it and nothing finished under it for
`DRIVER_GRACE`, it is an orphan. Its ticket is queued first in the lane this
run holds, to carry on from the stage it reached (the reload-yield
continuation, on the run's own terms), unless it has closed or blocked
meanwhile, which the run's record then says.

EXPECTED, not DEFECT: a restart enters this state legitimately every time an
agent was mid-stage, and repairing it is the guard.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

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
    DRIVER_GRACE,
    builtin_driver_absent,
    orchestration_lease_expired,
    quiet_since,
    subtree_orchestration_ids,
)
from loregarden.services.runs.run_interruption import blocked_by_interruption
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

ORPHAN_CONTINUE_MESSAGE = (
    "Its driver stopped while an agent finished the stage; the ticket is queued to continue"
)


def _driverless(session: Session, run: OrchestrationRun) -> bool:
    """Whether nothing drives `run` any more.

    A RUNNING run is judged on the driver registry, which is a fact about this
    process rather than an inference from a clock: see
    `run_concurrency.builtin_driver_absent`, the one predicate every in-scope
    reader of this question asks.

    The boot comparison below is the QUEUED branch's alone. A claim whose
    driver never reached `execute` has nothing in the registry to find, so
    reading its absence as death would reap every claim waiting for a lane;
    what did happen to such a claim is that the process holding it died, and
    `booted_at()` is exactly that fact. Inline rather than extracted because a
    second function asking it would be a second answer to this question, which
    is the class of defect this module was rewritten for.
    """
    if run.status is OrchestrationRunStatus.RUNNING:
        return builtin_driver_absent(session, run)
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
    """Entered when the run went quiet, which is the last moment it was known alive.

    Not the process boot: a driver can stop inside a living server, and in any
    process that never marked a boot `booted_at()` is None, so dating a
    violation by it told the monitor "for no time at all" about a lane that had
    been pinned for 21 minutes.
    """
    minutes = int(DRIVER_GRACE.total_seconds() // 60)
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=quiet_since(session, run),
            detail=(
                f"{run.run_code} is {run.status.value} with no driver inside it, no agent "
                f"run in flight and nothing finished under it for over {minutes} minutes "
                f"(last renewed {run.last_seen_at or run.started_at})"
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
            "Queued %d ticket(s) to continue after their driver stopped: %s",
            len(continued),
            ", ".join(continued),
        )
    return settled


ORCHESTRATIONS_OUTLIVE_NO_DRIVER = Invariant(
    name="orchestrations_outlive_no_driver",
    ticket="lg-work-model-2853",
    statement=(
        "no builtin orchestration stays active once nothing drives it and nothing runs under it"
    ),
    detect=orphaned_orchestrations,
    repair=continue_orphaned_orchestrations,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 4),
    expected_because=(
        "a restart kills every builtin driver thread; one whose agent survived is spared "
        "at boot, and its stage settles after the driver is gone. A driver that stops "
        "inside a living server (lg-carry-product-3536) leaves the same row"
    ),
)
