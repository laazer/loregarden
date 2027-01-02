"""A lane held through a capacity wait — the re-entry guard for lg-carry-product-3560.

The third of a bad state's four jobs (`docs/fixing-a-bad-state.md`). Prevention is
the yield itself (`capacity/lane_yield.py`) plus the AC2 census
(`test_capacity_wait_site_census.py`), which reddens when a blocking waiter is
added in a lane-holding module and not wrapped. This is the guard against a
writer that skips both: a process where no yielder was installed, a path added
after the census, a re-claim that never completed.

**The grace period is the whole difficulty.** A legitimate re-claim window looks
exactly like the defect — the run holds a lane and has a waiting lease — so a
detector keyed on that shape alone fires on every honest wait, and the repair
releases lanes out from under live runs. That is strictly worse than the state it
repairs, and it is the shape the sibling learning about releasing a lease whose
process still runs already paid for. So the condition is "continuously for longer
than one re-claim budget", clocked on the lease's own `requested_at` — the
durable record every writer of this state makes, not an in-process timer, which
is the flag the design rejected.

`_occupant_is_live`, `orchestration_holds_slot`, `orchestration_lease_expired`
and `_dead_orchestration_occupants` are NOT touched and nothing here
re-specifies them: this invariant sits upstream of that predicate, which is what
keeps lg-carry-product-3507's shapes true by construction.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.config import settings
from loregarden.models.domain import (
    AgentSlot,
    DockerLease,
    DockerLeaseStatus,
    InvariantReentry,
    OrchestrationRun,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.capacity.docker_ledger import as_utc
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.parallel_queue import LIVE_ORCHESTRATION_STATUSES
from loregarden.services.queue_lane_yield import release_lane
from sqlmodel import Session, col, select


def _reclaim_budget() -> float:
    """The grace before a busy lane with no yield is called re-entry.

    AC9 asks for "longer than one re-claim budget", and that budget is now
    `settings.lane_reclaim_wait_seconds` (60s), so this 1,800s is a grace *over*
    the budget rather than equal to it — the earlier wording here claimed it was
    the budget, which it is not. It stays the larger number on purpose, because
    the clock is the lease's `requested_at` and not a re-claim timer: the shape
    named is a waiter that never yielded at all, and the window between
    `reserve()` answering QUEUED and `lane_yielded` committing the yield is a
    legitimate busy-lane-with-no-column of its own. A grace at the budget itself
    would name that window, and the repair releases a lane — so the cost of
    being early is an interrupted run, and the cost of being late is one parked
    lane detected half an hour on.
    """
    return settings.gate_capacity_wait_seconds


def _busy_lane_waiters(session: Session) -> list[tuple[AgentSlot, OrchestrationRun, DockerLease]]:
    """Each busy lane whose orchestration is queued for capacity, with its lease.

    Keyed on `orchestration_run_id`, never on `holder_kind`: the agent-run and
    stage-docker arms stamp AGENT_RUN and wait in the `docker` pool, so a
    detector that asked the holder kind or filtered the pool would see the
    parent-lease arm and miss both of the others.
    """
    busy = [
        slot
        for slot in session.exec(select(AgentSlot).where(AgentSlot.is_available == False)).all()  # noqa: E712
        if slot.current_orchestration_run_id
    ]
    if not busy:
        return []
    run_ids = {slot.current_orchestration_run_id for slot in busy}
    runs = {
        run.id: run
        for run in session.exec(
            select(OrchestrationRun).where(col(OrchestrationRun.id).in_(run_ids))
        ).all()
    }
    leases = session.exec(
        select(DockerLease)
        .where(DockerLease.status == DockerLeaseStatus.WAITING)
        .where(col(DockerLease.orchestration_run_id).in_(run_ids))
    ).all()
    by_run: dict[str, DockerLease] = {}
    for lease in leases:
        key = lease.orchestration_run_id or ""
        oldest = by_run.get(key)
        if oldest is None or _waited(lease) > _waited(oldest):
            by_run[key] = lease

    found = []
    for slot in busy:
        run = runs.get(slot.current_orchestration_run_id or "")
        lease = by_run.get(slot.current_orchestration_run_id or "")
        if run is None or lease is None:
            continue
        if run.status not in LIVE_ORCHESTRATION_STATUSES:
            # A terminal run's lane is the dead-lane sweep's, not this one's.
            continue
        if run.yielded_slot_number is not None:
            # The run did exactly what the fix asks. Keyed on the ABSENCE of the
            # column: keyed on the lease alone this would name every correctly
            # yielded run and the repair would release a lane nobody holds.
            continue
        found.append((slot, run, lease))
    return found


def _waited(lease: DockerLease) -> float:
    requested = as_utc(lease.requested_at)
    return 0.0 if requested is None else (utcnow() - requested).total_seconds()


def lanes_held_through_a_capacity_wait(session: Session) -> list[Violation]:
    """Busy lanes whose run has been queued for capacity past one re-claim budget."""
    budget = _reclaim_budget()
    violations = []
    for slot, run, lease in _busy_lane_waiters(session):
        waited = _waited(lease)
        # "Longer than", so the budget itself is still inside the window: a `>=`
        # here fires on a wait that is still legitimate. Truncated to whole
        # seconds because the budget is stated in them — the microseconds between
        # a row being stamped and this pass reading it are not a wait, and
        # counting them would make the boundary depend on scheduling noise.
        if int(waited) <= budget:
            continue
        violations.append(
            Violation(
                subject_id=slot.id,
                ticket_id=run.ticket_id,
                entered_at=as_utc(lease.requested_at),
                detail=(
                    f"lane {slot.slot_number} is held by run {run.run_code}, which has been "
                    f"waiting {waited:.0f}s in the {lease.pool.value} capacity line "
                    f"(lease {lease.id}) without giving the lane back"
                ),
            )
        )
    return violations


def release_lanes_held_through_a_capacity_wait(
    session: Session, violations: Sequence[Violation]
) -> int:
    """Give each named lane back, and leave the capacity wait alone.

    The LANE, not the lease. The run is alive and still in line; taking its place
    in line away would convert a double-booked lane into a lost wait. The lane is
    the resource that should not be held, so the lane is what comes back.

    Re-checked here rather than trusted from `detect`: the world moves between
    the two, and a run whose re-claim completed in between must not lose its lane
    to a stale reading.
    """
    still_bad = {violation.subject_id for violation in lanes_held_through_a_capacity_wait(session)}
    repaired = 0
    for violation in violations:
        if violation.subject_id not in still_bad:
            continue
        slot = session.get(AgentSlot, violation.subject_id)
        if slot is None:
            continue
        release_lane(session, slot)
        repaired += 1
    if repaired:
        session.commit()
    return repaired


CAPACITY_WAITERS_HOLD_NO_LANE = Invariant(
    name="capacity_waiters_hold_no_lane",
    ticket="lg-carry-product-3560",
    statement=(
        "no execution lane is held by a run that has been queued for a capacity "
        "lease for longer than one re-claim budget"
    ),
    detect=lanes_held_through_a_capacity_wait,
    repair=release_lanes_held_through_a_capacity_wait,
    reentry=InvariantReentry.DEFECT,
    prevented_by=(
        "server/tests/test_capacity_wait_site_census.py::test_every_blocking_capacity_wait_is_classified"
    ),
    since=date(2027, 1, 1),
)
