"""Named groups of run statuses and ticket states, each defined once.

Every group here used to be re-declared module by module under its own name
(`IN_FLIGHT`, `SUPERVISED`, `_SETTLED`, `FINISHED`, `RESOLVED_STATES`,
`CLOSED_STATES`, …), and the copies drifted: "in flight" meant
``QUEUED`` + live in some modules and live only in others, with nothing in the
name saying which. A module that needs one of these groups imports it from
here; a module that genuinely needs a different set spells it out where it is
used, so the difference is visible.

Split out of `enums` (near its size cap), the same way `merge_queue_enums` was.
`test_status_groups` keeps the run groups a partition of `RunStatus`, so a new
status cannot join the enum without someone deciding which side it is on.
"""

from __future__ import annotations

from loregarden.models.domain.enums import RunStatus, TicketState

#: A run that has ended and will not change again.
TERMINAL_RUN_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}
)
#: A run whose agent has started and not ended: it holds a process (or is
#: paused on an approval) right now. Excludes ``QUEUED``, which has no
#: supervisor yet — `executor.execute` has not been entered, so nothing renews
#: its lease, and it can legitimately wait far longer than the lease for a slot.
#: Judging a queued run's liveness would reap exactly the runs waiting their turn.
IN_PROGRESS_RUN_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION}
)
#: A run that has not ended: queued, or in progress. The complement of
#: `TERMINAL_RUN_STATUSES`. ``QUEUED`` counts wherever a run claims something
#: before it starts: a parallel-queue slot is held from the moment it is
#: assigned, and a stage reads RUNNING while its run waits in the queue.
UNFINISHED_RUN_STATUSES: frozenset[RunStatus] = IN_PROGRESS_RUN_STATUSES | {RunStatus.QUEUED}

#: A ticket whose work is behind us: finished or abandoned.
CLOSED_TICKET_STATES: frozenset[TicketState] = frozenset({TicketState.DONE, TicketState.WONT_DO})
#: A ticket nothing more will be dispatched for: closed, or parked waiting on a
#: person while its siblings carry on.
SETTLED_TICKET_STATES: frozenset[TicketState] = CLOSED_TICKET_STATES | {TicketState.PARKED}
