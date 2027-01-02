"""What the lane board says about a run waiting for the machine, not for a lane.

On 2026-12-28 slot 5 of 6 read `status: running`, `run_id: ""`, `last_seen_at:
null` and an unmoved cursor for 64 minutes — the dead-lane shape of
lg-carry-product-3507 — and was settled with `complete_orchestration
status=succeeded`. The run was alive and 9th in line for its parent host lease.
The ambiguity cost a live run, and it cost it on `/api/parallel/status`, not in
`data/dev-server/server.log`, which said so all along.

So the snapshot carries two additive fields, both derived from the record EVERY
writer of this state is required to make — the `docker_leases` row:

* `capacity_wait`, a nullable object on every active-run card, for a run that
  still holds its lane through a wait (a process with no lane yielder installed,
  or the re-claim window). Null means "not in a capacity line", and the reader's
  branch is exactly `capacity_wait !== null` versus null plus a stale or absent
  `last_seen_at`.
* `waiting_for_capacity`, a top-level list of waiters that hold NO lane — the
  post-fix steady state. Without it a live run that gave its lane back would be
  on no surface whatever, which is strictly worse than the defect.

Three traps this was measured against, read-only over the live database:

1. `docker_leases.status` stores the enum's lowercase VALUE. Over 27,968 rows the
   column returns only `held` and `released`, so a predicate written
   `status = 'WAITING'` returns zero silently — indistinguishable from a quiet
   line, which is the usual state.
2. `pool` is not always `host`. The stage-docker arm waits in `docker`, so a read
   filtered on `pool == HOST` drops it entirely.
3. `position` is reset to 0 on release, so place in line comes from the line
   itself — the waiters in order — and never from a stored position. The same
   numbers `_waiters`/`estimate_waits` gave the operator in the log, because two
   vocabularies for one line means the two tabs of the same page can disagree
   about the same lease.

One batch read for the whole snapshot, layered exactly as `_repair_holds` is: the
board polls every five seconds against SQLite's single file lock, and a query per
lane per poll is what that lock is least able to afford.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from loregarden.models.domain import (
    AgentSlot,
    DockerLease,
    DockerLeaseStatus,
    OrchestrationRun,
)
from loregarden.services.capacity.docker_board import stall_after_seconds
from loregarden.services.capacity.docker_ledger import OCCUPYING, as_utc, last_seen_at
from loregarden.services.capacity.docker_wait_estimate import UNKNOWN_WAIT, estimate_waits
from loregarden.services.parallel_queue import LIVE_ORCHESTRATION_STATUSES
from sqlmodel import Session, and_, col, or_, select


@dataclass(frozen=True)
class CapacityWaits:
    """Every lane-holding capacity wait in one snapshot, read once.

    `by_orchestration` answers the lane card's question ("is this lane waiting
    for the machine?"); `lane_less` is the band's list, in place-in-line order.
    """

    by_orchestration: dict[str, dict]
    lane_less: list[dict]


def read_capacity_waits(session: Session) -> CapacityWaits:
    """The waits the board draws, from the ledger, in a bounded number of reads.

    Only a waiter naming an orchestration run is ours: 1,393 pre-push host waits
    of >=60s in 30 days are a person's or a hook's command, which holds no
    execution lane. Those are the Machine board's rows; the lane board answers
    for lanes.
    """
    now = datetime.now(timezone.utc)
    # One read for both states the band draws: the line itself, and the leases
    # already granted to a run that is between lanes. Granted rows are filtered
    # to ours so a machine full of pre-push holders costs nothing here.
    leases = session.exec(
        select(DockerLease)
        .where(
            or_(
                DockerLease.status == DockerLeaseStatus.WAITING,
                and_(
                    col(DockerLease.status).in_(OCCUPYING),
                    col(DockerLease.orchestration_run_id).is_not(None),
                ),
            )
        )
        .order_by(col(DockerLease.position), col(DockerLease.requested_at), col(DockerLease.id))
    ).all()
    # Place in line is the waiter's index in the line, not its stored position:
    # `position` is reset to 0 on release, so a released row reads as the head.
    # Counted over every waiter, ours and not: a pre-push claim ahead of a run
    # is still ahead of it.
    places = {
        lease.id: place
        for place, lease in enumerate(
            (row for row in leases if row.status is DockerLeaseStatus.WAITING), start=1
        )
    }
    ours = [lease for lease in leases if lease.orchestration_run_id]
    if not ours:
        return CapacityWaits(by_orchestration={}, lane_less=[])

    estimates = estimate_waits(session, now=now) if places else {}
    # Which of them still occupies a lane, asked of the lanes themselves rather
    # than of `yielded_slot_number`: a waiter that never held a lane at all (an
    # agent run's own host claim before its first transition gate) has no
    # yielded lane and no card either, and keying on the column would leave it
    # on no surface whatever.
    occupying = {
        slot.current_orchestration_run_id
        for slot in session.exec(select(AgentSlot)).all()
        if slot.current_orchestration_run_id
    }
    runs = {
        run.id: run
        for run in session.exec(
            select(OrchestrationRun).where(
                col(OrchestrationRun.id).in_({lease.orchestration_run_id for lease in ours})
            )
        ).all()
    }

    by_orchestration: dict[str, dict] = {}
    lane_less: list[dict] = []
    for run_id, lease in _one_lease_per_run(ours).items():
        run = runs.get(run_id)
        if run is None or run.status not in LIVE_ORCHESTRATION_STATUSES:
            continue
        if run.id in occupying:
            # A run still holding its lane through a wait belongs on its card —
            # the no-yielder process, or the re-claim window. One holding its
            # lane and its lease is an ordinary working lane and says nothing.
            if lease.status is DockerLeaseStatus.WAITING:
                by_orchestration[run.id] = _capacity_wait(
                    lease, place=places[lease.id], estimates=estimates, now=now
                )
            continue
        if lease.status is DockerLeaseStatus.WAITING:
            reclaiming = False
            wait = _capacity_wait(lease, place=places[lease.id], estimates=estimates, now=now)
        elif run.yielded_slot_number is not None:
            # D13: granted, and not yet back in a lane. The row stays until the
            # run appears in one, because removing it on the grant opens a
            # window in which a live run is on no surface at all — strictly
            # worse than the defect being fixed. It is in no line, so it has no
            # place in one and nothing to forecast; `poll_stalled` is a waiter's
            # question and a granted lease is not polled.
            reclaiming = True
            wait = _capacity_wait(lease, place=0, estimates={}, now=now)
            wait["poll_stalled"] = False
        else:
            continue
        lane_less.append(
            {
                "orchestration_run_id": run.id,
                "ticket_id": run.ticket_id,
                "workspace_id": run.workspace_id,
                "returns_to_slot": run.yielded_slot_number,
                "reclaiming": reclaiming,
                **wait,
            }
        )

    lane_less.sort(key=lambda row: row["place_in_line"])
    return CapacityWaits(by_orchestration=by_orchestration, lane_less=lane_less)


def _one_lease_per_run(leases: list[DockerLease]) -> dict[str, DockerLease]:
    """The lease that answers for each run: its place in line, or its grant.

    A run holds several at once — measured on a snapshot of the live database, a
    single run carried two granted host leases beside the one it was queued on —
    and a row per lease drew that one run three times in the band, which is the
    board contradicting itself about one run. The WAITING lease wins outright: a
    run that is in line is in line, whatever else it has been granted. Among
    several of a kind the longest-standing wins, because that is the wait the
    operator is being asked about.
    """
    best: dict[str, DockerLease] = {}
    for lease in leases:
        run_id = lease.orchestration_run_id or ""
        held = best.get(run_id)
        if held is None:
            best[run_id] = lease
            continue
        waiting_now = lease.status is DockerLeaseStatus.WAITING
        waiting_held = held.status is DockerLeaseStatus.WAITING
        if waiting_now != waiting_held:
            if waiting_now:
                best[run_id] = lease
            continue
        if _requested(lease) < _requested(held):
            best[run_id] = lease
    return best


def _requested(lease: DockerLease) -> datetime:
    """When this claim joined, for picking the longest-standing of a run's own."""
    return as_utc(lease.requested_at) or datetime.min.replace(tzinfo=timezone.utc)


def _capacity_wait(lease: DockerLease, *, place: int, estimates: dict, now: datetime) -> dict:
    """D6's object: which line, where in it, how long, and what it asked for."""
    requested_at = as_utc(lease.requested_at)
    seen = last_seen_at(lease)
    unseen = (now - seen).total_seconds() if seen else None
    estimate = estimates.get(lease.id, UNKNOWN_WAIT)
    return {
        # `pool` is part of the object precisely because it is not always host:
        # a reader that assumed one line could not say which this is.
        "pool": lease.pool.value,
        "place_in_line": place,
        # Never negative: a reclaiming row is in no line, so it is ahead of
        # nothing rather than behind minus one.
        "ahead": max(0, place - 1),
        "waiting_seconds": (int((now - requested_at).total_seconds()) if requested_at else 0),
        **estimate.as_dict(),
        "cpus": lease.cpus,
        "memory_mb": lease.memory_mb,
        "lease_id": lease.id,
        # Age alone cannot tell a stuck waiter from a patient one at the back of
        # a long line; whether its polls stopped can. The same reading and the
        # same threshold the Machine board uses, so the two cannot disagree.
        "poll_stalled": unseen is not None and unseen > stall_after_seconds(),
    }
