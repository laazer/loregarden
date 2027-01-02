"""A run waiting for a capacity lease gives its execution lane back.

An execution lane and a capacity lease are two separate scarce resources, and
until lg-carry-product-3560 a run held the first while queueing for the second.
Observed 2026-12-28: slot 5 of 6 held by `orch_e1014c` for 64 minutes while the
run was 9th in line for a 0.5-cpu parent host lease, `orch_5b2359` 10th behind it
holding another. Two of six lanes parked, `start_initiative_work` answering "All
6 execution slots are busy", and ready critical-path tickets queued behind runs
that were themselves queued.

So the wait region gives the lane back on entry and takes one back on every exit
— grant, stall give-up, `CapacityWaitStopped`, and any exception — through
`lane_yielded`, one context manager with one `finally`. A yield/restore *pair* at
each call site is the shape this deliberately is not: it restores on the happy
path and loses the lane for the life of the process on every other, which is
worse than the defect it replaces.

**Why a registry and not an import.** Measured: `import
loregarden.services.parallel_queue` transitively loads both
`loregarden.services.orchestration_capacity` and
`loregarden.services.gates.gate_runner`, while none of the capacity or gate
modules loads `parallel_queue`. Any edge from the capacity side to the queue side
closes a cycle. `queue_lane_yield` installs the real yielder on import, exactly
as `queue_dispatch` installs the lane dispatcher and for the identical reason:
resolving the collaborator at *runtime* is what breaks the cycle.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol

from loregarden.config import settings
from loregarden.models.domain.enums_capacity import DockerLeaseEndReason
from loregarden.services.capacity.docker_leases import DockerReservation, release_lease
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: How often the re-claim asks the pool again. The same cadence a lane release
#: is committed at, so a lane freed by a finishing run is seen within a second.
RECLAIM_POLL_SECONDS = 1.0


class LaneReclaimFailed(RuntimeError):
    """The wait is over and no execution lane could be had back.

    Raised rather than returned, and never swallowed: the one outcome worse
    than the defect is a run continuing with no lane, which breaks the pool's
    own limit. Each call site's existing error path turns this into the refusal
    it already reports — `GateCapacityUnavailable`/UNAVAILABLE for a gate,
    `HostCapacityUnavailable` for a run's host claim.
    """


class LaneYielder(Protocol):
    """How the queue gives a lane back and takes one again.

    Implemented by `queue_lane_yield.QueueLaneYielder`, which is the only
    implementation in the tree; the protocol exists so this module never imports
    it (see the module docstring).
    """

    def yield_lane(self, session: Session, orchestration_run_id: str) -> int | None:
        """Release this run's lane. Returns the number freed, or None if it held none."""

    def reclaim_lane(
        self, session: Session, orchestration_run_id: str, *, preferred: int | None
    ) -> int | None:
        """Take a lane back, `preferred` first. Returns the number taken, or None."""


_yielder: LaneYielder | None = None
#: One warning per process when nothing is installed, not one per wait: a server
#: with no yielder would otherwise fill its log with the same line every minute.
_warned = False


def set_lane_yielder(yielder: LaneYielder | None) -> None:
    """Install the yielder, or clear it. Called by `queue_lane_yield` on import."""
    global _yielder, _warned
    _yielder = yielder
    _warned = False


@contextmanager
def lane_yielded(
    session: Session,
    orchestration_run_id: str | None,
    *,
    reclaim_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[int | None]:
    """Hold no execution lane for the duration of the block.

    Yields the lane number given back, or None when the caller held none — an
    ad-hoc waiter (a person's command, the merge queue's) has no orchestration
    run and holds no lane, so asking the queue about it would be a read for
    nothing.

    The re-claim **polls** for up to `reclaim_seconds`
    (`settings.lane_reclaim_wait_seconds` by default) rather than asking once. A
    one-shot re-claim refuses a run whose lane frees a second later, and a
    refusal here ends the run's whole transition — the pool turns over in
    seconds, so waiting a few for it is strictly better than reporting
    UNAVAILABLE. `clock` and `sleep` are the seam that makes the poll testable;
    the suite pins the budget to 0 and a test of the poll sets its own.

    Raises `LaneReclaimFailed` when the block finished and no lane was free
    within that budget. On that path the run holds nothing, which is why the
    caller must report its refusal rather than carry on.
    """
    if not orchestration_run_id:
        yield None
        return

    yielder = _yielder
    if yielder is None:
        _warn_once()
        yield None
        return

    yielded = yielder.yield_lane(session, orchestration_run_id)
    try:
        yield yielded
    finally:
        # In the `finally`, so the lane comes back on the grant, on the stall
        # give-up, on `CapacityWaitStopped` — raised from inside the wait, so a
        # restore written after the call never runs — and on any exception.
        budget = settings.lane_reclaim_wait_seconds if reclaim_seconds is None else reclaim_seconds
        taken = _reclaim_within(
            yielder,
            session,
            orchestration_run_id,
            preferred=yielded,
            budget=budget,
            clock=clock,
            sleep=sleep,
        )
        if yielded is not None and taken is None:
            raise LaneReclaimFailed(
                f"Run {orchestration_run_id} gave lane {yielded} back to wait for capacity "
                f"and no lane was free again within {budget:.0f}s"
            )


def wait_without_a_lane(
    session: Session,
    orchestration_run_id: str | None,
    wait: Callable[[], DockerReservation],
    *,
    reclaim_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> DockerReservation:
    """Run `wait` holding no execution lane, and never hold capacity we cannot use.

    Every lane-holding capacity wait goes through here rather than through
    `lane_yielded` directly, for one reason the four call sites could not carry
    separately: `LaneReclaimFailed` is raised from the context manager's
    `finally`, which runs *after* the wait has already returned a GRANTED
    reservation. So it unwinds straight past each site's only cleanup, every one
    of them guarded by `if not reservation.granted` — and the lease it leaves
    behind is not a waiter nobody polls but a HELD one, with `holder_pid` set to
    the live server, so neither the abandonment sweep nor the dead-holder reaper
    takes it. It would occupy its cpus and memory until TTL, shrinking the very
    host pool whose contention this ticket is about, and
    `capacity_waiters_hold_no_lane` repairs lanes rather than leases, so nothing
    would detect it.

    Releasing it here is the one placement that cannot be forgotten by a site
    added later; the alternative is the same four lines at four sites, which is
    the per-site blind spot this whole fix exists to stop being.

    Raises `LaneReclaimFailed` with the lease already handed back. The caller
    turns it into the refusal it already reports — `HostCapacityUnavailable`,
    `DockerCapacityUnavailable`, gate UNAVAILABLE — because a run must never
    carry on holding no lane.
    """
    reservation: DockerReservation | None = None
    try:
        with lane_yielded(
            session,
            orchestration_run_id,
            reclaim_seconds=reclaim_seconds,
            clock=clock,
            sleep=sleep,
        ):
            reservation = wait()
            return reservation
    except LaneReclaimFailed:
        if reservation is not None and reservation.granted and reservation.lease_id:
            released = release_lease(
                session, reservation.lease_id, reason=DockerLeaseEndReason.RELEASED
            )
            logger.warning(
                "Run %s was granted capacity (lease %s) and could not get an execution lane "
                "back, so the lease was handed straight back (released=%s)",
                orchestration_run_id,
                reservation.lease_id,
                released,
            )
            reservation.lease_id = ""
        raise


def _reclaim_within(
    yielder: LaneYielder,
    session: Session,
    orchestration_run_id: str,
    *,
    preferred: int | None,
    budget: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> int | None:
    """Ask for a lane back until one is had or the budget runs out.

    Always asks at least once, so a zero budget is "ask once" rather than "do
    not ask" — the refusal it would otherwise report is indistinguishable from
    never having tried.
    """
    started = clock()
    while True:
        taken = yielder.reclaim_lane(session, orchestration_run_id, preferred=preferred)
        if taken is not None:
            return taken
        if clock() - started >= budget:
            return None
        sleep(min(RECLAIM_POLL_SECONDS, max(0.05, budget / 10)))


def _warn_once() -> None:
    global _warned
    if _warned:
        return
    _warned = True
    logger.warning(
        "No lane yielder is installed, so a run waiting for capacity keeps its execution "
        "lane for the whole wait (lg-carry-product-3560). Import "
        "loregarden.services.queue_lane_yield in this process, as queue_dispatch does."
    )
