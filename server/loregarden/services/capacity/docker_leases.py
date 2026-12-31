"""The docker capacity ledger: reserve, hold, hand back.

Shaped after `queue_admission.Reservation` because it solves the same problem
one resource over — *reserve, don't dispatch*. The caller gets a claim back and
starts its own containers; this service never runs docker, and could not, since
`docker_subprocess` refuses every verb that would.

**Granting happens in exactly one place.** `reserve` inserts a row as `WAITING`
and then runs `drain_waiters`, which is the only function that can move a lease
to `HELD`. Nothing anywhere does "read the totals, decide there is room, then
insert" — that is select-then-mutate, the defect `claim_free_slot` was written
to remove, and with two processes on one SQLite file (the server and the
in-process CLI) it double-books. The decision and the grant are one conditional
UPDATE whose WHERE clause carries every dimension at once, so the database picks
the winner.

**`bind` is not decoration.** Capacity has to be reserved *before*
`docker compose up` runs, and the project and container names only exist
*after*. Binding them is what upgrades a lease from "reapable when its clock
runs out" to "reapable when docker agrees nothing of it is running" — the whole
difference between a TTL that guesses and one that checks.

**Head-of-line, with one exception.** The drain stops at the first waiter that
does not fit. A stream of small claims would otherwise starve a large one
indefinitely. The exception is a small host claim (an agent run's standing
lease, or light work such as a push), which may pass a blocked head when doing
so cannot delay it (`capacity_passing`). General backfill
(lg-machine-resource-1925) is not here.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from loregarden.config import settings
from loregarden.core.process_liveness import pid_alive
from loregarden.models.domain import (
    CapacityClass,
    CapacityPool,
    DockerCapacityPool,
    DockerFootprint,
    DockerGrantState,
    DockerHolderKind,
    DockerLease,
    DockerLeaseEndReason,
    DockerLeaseStatus,
    DockerWaitBasis,
)
from loregarden.models.domain.docker_tables import GLOBAL_POOL_ID, POOL_ROW_IDS
from loregarden.models.domain.enums_capacity import DockerCeilingSource
from loregarden.services.capacity.capacity_launcher import launcher_gone
from loregarden.services.capacity.capacity_passing import STANDING_KINDS, may_pass_now, next_to_pass
from loregarden.services.capacity.docker_capacity import (
    Ceiling,
    DockerInvoke,
    resolve_ceiling,
    resolve_weights,
)
from loregarden.services.capacity.docker_ledger import (
    CHARGED_BY,
    CHARGED_POOLS,
    OCCUPYING,
    as_utc,
    booked,
    heartbeat_stale,
    load_gate_cpus,
    load_pool,
    pool_ceiling,
    priority_position,
    shortfalls,
)
from loregarden.services.capacity.docker_subprocess import run_docker
from loregarden.services.capacity.docker_wait_estimate import (
    UNKNOWN_WAIT,
    WaitEstimate,
    estimate_waits,
    poll_interval_for,
)
from loregarden.services.capacity.expected_time import expected_time
from loregarden.services.capacity.host_capacity import (
    ExternalLoad,
    host_external_load,
    resolve_host_ceiling,
)
from loregarden.services.sweep_limit import first_grantable
from sqlalchemy import bindparam, func, text, update
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How long a claim keeps re-trying a lost revision race while the pool still
#: fits it. A *count* was the wrong bound here: with eight claimants for three
#: slots a claimant could lose four consecutive races to other winners and be
#: queued with a slot free ("3 fit; 2 are held" — lg-workflow-integrity-735).
#: The honest exit is "full, not contended"; this budget only stops a claimant
#: spinning forever under pathological contention, and is seconds, not tries.
CLAIM_CONTENTION_BUDGET_SECONDS = 5.0

#: Why a request could not be granted, as a closed set the payloads quote.
REJECT_DISABLED = "capacity_ledger_disabled"
REJECT_DOCKER_UNAVAILABLE = "docker_unavailable"
REJECT_HOST_UNAVAILABLE = "host_unavailable"
REJECT_EXCEEDS_CAPACITY = "exceeds_capacity"
REJECT_UNKNOWN_LEASE = "unknown_lease"
REJECT_LEASE_NOT_HELD = "lease_not_held"
REJECT_PARENT_NOT_HELD = "parent_not_held"
REJECT_PARENT_POOL_MISMATCH = "parent_pool_mismatch"
REJECT_EXCEEDS_PARENT_GRANT = "exceeds_parent_grant"


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class DockerReservation:
    """A granted claim, a place in line, or a refusal — and what to do next.

    Mirrors `queue_admission.Reservation`, including `reused`: a run that already
    holds a lease gets that one back rather than a second. One run holding two
    claims is the `AgentSlot` double-claim bug (lg-workflow-integrity-568) in a
    new table, and it is also what makes "release by run id" ambiguous. The
    ambiguity is removed by not creating it.
    """

    state: DockerGrantState
    lease_id: str = ""
    position: int | None = None
    ahead: int = 0
    cpus: float = 0.0
    memory_mb: int = 0
    expires_at: datetime | None = None
    #: When this claim is expected to start, and what kind of number that is.
    #: Unknown when nothing on record can predict it, never a stand-in
    #: constant — see `docker_wait_estimate`.
    estimate: WaitEstimate = UNKNOWN_WAIT
    #: When the caller should ask again, scaled to the wait above.
    poll_after_seconds: int = 0
    message: str = ""
    error_kind: str = ""
    reused: bool = False
    _session: Session | None = field(default=None, repr=False)

    @property
    def granted(self) -> bool:
        return self.state is DockerGrantState.GRANTED

    def bind(self, *, compose_project: str = "", container_names: list[str] | None = None) -> None:
        """Record what the holder actually started.

        Until this lands the lease is reapable on its clock alone, because there
        is nothing docker could be asked about. Callers that start containers
        and never bind get TTL-only semantics — correct, but blunter than they
        need to be.
        """
        if not self.granted or not self._session:
            return
        names = list(container_names or [])
        lease = self._session.get(DockerLease, self.lease_id)
        if lease is None or lease.status is not DockerLeaseStatus.HELD:
            return
        if compose_project:
            lease.compose_project = compose_project
        if names:
            lease.container_names_json = json.dumps(names)
        self._session.add(lease)
        self._session.commit()

    def renew(self, *, ttl_seconds: int | None = None) -> datetime | None:
        """Push the expiry out. The heartbeat, for a holder with no run behind it."""
        if not self.granted or not self._session:
            return None
        expiry = renew_lease(self._session, self.lease_id, ttl_seconds=ttl_seconds)
        if expiry is not None:
            self.expires_at = expiry
        return expiry

    def release(self, *, reason: DockerLeaseEndReason = DockerLeaseEndReason.RELEASED) -> None:
        """Hand the capacity back. A no-op on a lease the reaper already ended.

        The same "still mine?" guard `Reservation.release` uses: releasing a
        lease that has already been settled would decrement the pool twice and
        let admission run past its own ceiling.
        """
        if not self.granted or not self._session:
            return
        release_lease(self._session, self.lease_id, reason=reason)

    def as_dict(self) -> dict:
        return {
            "state": self.state.value,
            "lease_id": self.lease_id,
            "position": self.position,
            "ahead": self.ahead,
            "cpus": self.cpus,
            "memory_mb": self.memory_mb,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            **self.estimate.as_dict(),
            "poll_after_seconds": self.poll_after_seconds or None,
            "renew_after_seconds": None,
            "message": self.message,
            "error_kind": self.error_kind,
            "reused": self.reused,
        }


# ---- pool primitives ---------------------------------------------------


def refresh_ceiling(
    session: Session,
    *,
    pool_name: CapacityPool = CapacityPool.DOCKER,
    invoke: DockerInvoke = run_docker,
    use_cache: bool = True,
) -> Ceiling:
    """Re-measure one pool and record the result on its row.

    Writes the ceiling into the pool so that every racer is judged by one
    number: if each claim carried its own locally cached measurement, two
    processes with different cache ages would enforce different limits.
    """
    pool = load_pool(session, pool_name)
    previous = pool_ceiling(pool)
    external = ExternalLoad(cpus=0.0)
    if pool_name is CapacityPool.HOST:
        ceiling = resolve_host_ceiling(previous=previous)
        # What agents use past their bookings is the ledger's, not outside load:
        # counted once, as overuse, rather than again in `external_cpus`.
        external = host_external_load(ceiling, held_cpus=pool.held_cpus + pool.overuse_cpus)
    else:
        ceiling = resolve_ceiling(invoke=invoke, previous=previous, use_cache=use_cache)
    pool = load_pool(session, pool_name)
    pool.ceiling_cpus = ceiling.cpus
    pool.ceiling_memory_mb = ceiling.memory_mb
    pool.ceiling_leases = ceiling.leases
    pool.ceiling_source = ceiling.source
    pool.probed_at = ceiling.probed_at
    pool.probe_error = "; ".join(error for error in (ceiling.error, external.error) if error)
    pool.external_cpus = external.cpus
    pool.host_load_per_cpu = external.load_per_cpu
    session.add(pool)
    session.commit()
    return ceiling


# The running totals `repair_pool` recomputes, as SQL over the ledger.
_HELD_CPUS = """(SELECT COALESCE(SUM(cpus - covered_cpus), 0) FROM docker_leases
                 WHERE status IN :occupying AND pool IN :charged_by)"""
_HELD_MEMORY = """(SELECT COALESCE(SUM(memory_mb - covered_memory_mb), 0) FROM docker_leases
                   WHERE status IN :occupying AND pool IN :charged_by)"""
_HELD_COUNT = """(SELECT COUNT(*) FROM docker_leases
                  WHERE status IN :occupying AND pool IN :charged_by AND takes_slot)"""
_CHILD_CPUS = """(SELECT COALESCE(SUM(child.covered_cpus), 0) FROM docker_leases AS child
                  WHERE child.parent_lease_id = docker_leases.id
                  AND child.status IN :occupying)"""
_CHILD_MEMORY = """(SELECT COALESCE(SUM(child.covered_memory_mb), 0) FROM docker_leases AS child
                    WHERE child.parent_lease_id = docker_leases.id
                    AND child.status IN :occupying)"""
#: CPU totals are float sums; a claim adds and subtracts them one at a time, so
#: the stored value can differ from the recomputed sum in the last bits.
_CPU_EPSILON = "1e-9"

_POOL_DRIFTED = f"""(ABS(held_cpus - {_HELD_CPUS}) > {_CPU_EPSILON}
                     OR held_memory_mb != {_HELD_MEMORY}
                     OR held_count != {_HELD_COUNT})"""
_LEASE_DRIFTED = f"""(ABS(child_covered_cpus - {_CHILD_CPUS}) > {_CPU_EPSILON}
                      OR child_covered_memory_mb != {_CHILD_MEMORY})"""

_POOL_DRIFT = text(
    f"SELECT 1 FROM docker_capacity_pool WHERE id = :pool_id AND {_POOL_DRIFTED}"
).bindparams(bindparam("occupying", expanding=True), bindparam("charged_by", expanding=True))
_POOL_REPAIR = text(
    f"""
    UPDATE docker_capacity_pool
    SET held_cpus = {_HELD_CPUS},
        held_memory_mb = {_HELD_MEMORY},
        held_count = {_HELD_COUNT},
        revision = revision + 1
    WHERE id = :pool_id AND {_POOL_DRIFTED}
    """
).bindparams(bindparam("occupying", expanding=True), bindparam("charged_by", expanding=True))
_LEASE_DRIFT = text(
    f"SELECT 1 FROM docker_leases WHERE status IN :occupying AND {_LEASE_DRIFTED} LIMIT 1"
).bindparams(bindparam("occupying", expanding=True))
_LEASE_REPAIR = text(
    f"""
    UPDATE docker_leases
    SET child_covered_cpus = {_CHILD_CPUS},
        child_covered_memory_mb = {_CHILD_MEMORY}
    WHERE status IN :occupying AND {_LEASE_DRIFTED}
    """
).bindparams(bindparam("occupying", expanding=True))


def repair_pool(session: Session) -> None:
    """Recompute every pool's running totals from the ledger, which is authoritative.

    One statement per pool and one commit for all of them, so it is atomic
    against a concurrent claim. This is what bounds the damage from a process
    killed between the pool update and the row commit: capacity leaks for one
    sweep interval rather than until a restart. Each pool sums the leases
    charged to it — the host pool counts docker claims too.
    """
    occupying = [status.value for status in OCCUPYING]
    pool_params = [
        {
            "occupying": occupying,
            "charged_by": [claim.value for claim in CHARGED_BY[pool]],
            "pool_id": POOL_ROW_IDS[pool],
        }
        for pool in CapacityPool
    ]
    for pool in CapacityPool:
        load_pool(session, pool)
    # Read first, write only what drifted. This runs on every reconcile pass
    # while anything holds capacity, and the totals almost always already
    # match. An unconditional UPDATE took SQLite's write lock every 30s and
    # bumped `revision`, which made a concurrent `claim_pool_capacity` lose its
    # compare-and-swap and retry for a change that never happened. The writes
    # carry the same drift predicate, so each is still one atomic statement.
    connection = session.connection()
    drifted_pools = [
        params
        for params in pool_params
        if connection.execute(_POOL_DRIFT, params).first() is not None
    ]
    leases_drifted = connection.execute(_LEASE_DRIFT, {"occupying": occupying}).first() is not None
    for params in drifted_pools:
        connection.execute(_POOL_REPAIR, params)
    if leases_drifted:
        # A parent's drawn total is derived the same way, from its live children.
        connection.execute(_LEASE_REPAIR, {"occupying": occupying})
    session.commit()


def claim_pool_capacity(
    session: Session,
    *,
    pool_id: str,
    cpus: float,
    memory_mb: int,
    revision: int,
    count: int = 1,
    load_gate: bool = False,
    count_overuse: bool = False,
) -> bool:
    """Book `cpus`/`memory_mb` (and `count` lease slots) against one pool, or say it did not fit.

    Does not commit: a caller booking several pools, or a pool and a parent's
    cover, commits them together or rolls them all back.

    Every dimension is in the WHERE clause, so the database decides. Satisfying
    cpus while over-booking memory is not reachable from here — which it would
    be if the two were checked in Python and written afterwards.

    ``services/tickets/ticket_revision_guard.claim_ticket_revision`` is this function's
    twin on ``tickets.revision``, and follows it deliberately: same single
    guarded UPDATE, same revision bump in the same statement, same "commits
    nothing" contract. Change the shape here and that module is the other place
    to look.
    """
    held_cpus = DockerCapacityPool.held_cpus
    if count_overuse:
        # Agent runs' use past their bookings (`docker_ledger.overuse_gate_cpus`),
        # read from the same row `revision` pins.
        held_cpus = held_cpus + DockerCapacityPool.overuse_cpus
    if load_gate:
        # Outside load counts as held for this claim (`docker_ledger.load_gate_cpus`
        # decided it applies, from the row `revision` pins).
        held_cpus = held_cpus + DockerCapacityPool.external_cpus
    result = session.exec(
        update(DockerCapacityPool)
        .where(DockerCapacityPool.id == pool_id)
        .where(DockerCapacityPool.revision == revision)
        .where(held_cpus + cpus <= DockerCapacityPool.ceiling_cpus)
        .where(
            DockerCapacityPool.held_memory_mb + memory_mb <= DockerCapacityPool.ceiling_memory_mb
        )
        .where(DockerCapacityPool.held_count + count <= DockerCapacityPool.ceiling_leases)
        .values(
            held_cpus=DockerCapacityPool.held_cpus + cpus,
            held_memory_mb=DockerCapacityPool.held_memory_mb + memory_mb,
            held_count=DockerCapacityPool.held_count + count,
            revision=DockerCapacityPool.revision + 1,
        )
        .execution_options(synchronize_session=False)
    )
    return bool(result.rowcount == 1)


def _at_least_zero(expression):
    """`MAX(expression, 0)` — SQLite's two-argument MAX, as a scalar."""
    return func.max(expression, 0)


def _return_capacity(session: Session, lease: DockerLease) -> None:
    """Give a lease's booking back to every pool it was charged to, clamped at zero.

    Clamped because a double release must not drive the totals negative and
    hand out capacity that does not exist — the clamp turns a bug into a
    conservative number rather than an over-booking.
    """
    booking = booked(lease)
    for pool in CHARGED_POOLS[lease.pool]:
        session.exec(
            update(DockerCapacityPool)
            .where(DockerCapacityPool.id == POOL_ROW_IDS[pool])
            .values(
                held_cpus=_at_least_zero(DockerCapacityPool.held_cpus - booking.cpus),
                held_memory_mb=_at_least_zero(
                    DockerCapacityPool.held_memory_mb - booking.memory_mb
                ),
                held_count=_at_least_zero(DockerCapacityPool.held_count - booking.count),
                revision=DockerCapacityPool.revision + 1,
            )
            .execution_options(synchronize_session=False)
        )


# ---- the queue ---------------------------------------------------------


def take_position(session: Session) -> int:
    """The next place in line, incremented and read in one statement.

    `UPDATE … RETURNING` rather than compare-and-set on the value read first.
    The CAS version was correct but not live: under an eight-way arrival it
    exhausted its retries and raised, turning contention — the one condition
    this whole feature exists to handle — into a crashed reservation. An atomic
    increment cannot lose a race, so it needs no retries and has no give-up path.

    The counter lives on the docker row for both pools — one line, one order —
    so that row must exist even for a host-only claim.
    """
    load_pool(session)
    row = (
        session.connection()
        .execute(
            text(
                "UPDATE docker_capacity_pool SET next_position = next_position + 1 "
                "WHERE id = :pool_id RETURNING next_position"
            ),
            {"pool_id": GLOBAL_POOL_ID},
        )
        .one_or_none()
    )
    session.commit()
    if row is None:  # pragma: no cover — load_pool guarantees the row exists
        raise RuntimeError("docker_capacity_pool disappeared while claiming a queue position")
    # RETURNING gives the value after the update, so the position handed out is
    # the one before it.
    return int(row[0]) - 1


def _waiters(session: Session) -> list[DockerLease]:
    return list(
        session.exec(
            select(DockerLease)
            .where(DockerLease.status == DockerLeaseStatus.WAITING)
            .order_by(DockerLease.position)
        ).all()
    )


def drain_waiters(session: Session) -> list[str]:
    """Promote the front of the queue for as long as it fits. The only granter.

    Head-of-line: the walk stops at the first waiter that does not fit rather
    than looking past it for something smaller. Skipping is how a stream of
    light claims starves a heavy one forever. The one claim it does look past
    the head for is a small host claim that cannot delay it
    (`_book_next_grant`).

    Returns the ids promoted, so a caller can tell an operator what its release
    set moving.
    """
    promoted: list[str] = []
    if _head_waiter(session) is not None:
        _refresh_stale_host_load(session)
    # The head is re-read on every pass rather than walked from one snapshot of
    # the line. A snapshot misses a claimant that arrived during this drain —
    # and one that arrived while this drain held a booking it was about to
    # refund saw the pool full, was refused by its own drain, and stopped. After
    # the refund this drain was the only one left to promote it, and it walked a
    # list that did not contain it: a free slot beside a waiting lease, with
    # nobody left to drain ("3 fit; 2 are held", 3 of 40 eight-way runs).
    while (lease := _head_waiter(session)) is not None:
        # Capacity first, then the row — and the order is the whole correctness
        # argument, arrived at by getting it wrong twice.
        #
        # Booking without claiming the row lets two concurrent drains (and every
        # reserve runs one) each book capacity for the same waiter: measured at
        # `held_count=3` against two HELD rows in 5 of 12 eight-way runs, which
        # leaks a unit of capacity permanently.
        #
        # Claiming the row first, by flipping it to HELD as a lock, is worse. A
        # peer's `reserve` reads that row before the booking resolves and
        # reports GRANTED to a caller whose lease is about to go back into the
        # queue — telling somebody they may start containers on capacity they do
        # not hold. Over-reporting beat under-reporting in 5 of 12 runs too.
        #
        # So: book, then compare-and-set the row, then refund if the row was
        # lost. The refund window over-counts the pool for an instant, which
        # errs towards refusing a claim rather than double-granting one.
        booked_for = _book_next_grant(session, lease)
        if booked_for is None:
            break  # the head does not fit, which is what head-of-line means
        lease = booked_for

        if not _claim_promotion(session, lease):
            # A peer took this waiter, so it is no longer WAITING and the next
            # read returns whoever is first now — including anyone refused while
            # this booking made the pool look full.
            _return_capacity(session, lease)
            session.commit()
            continue

        promoted.append(lease.id)
    return promoted


def _book_next_grant(session: Session, head: DockerLease) -> DockerLease | None:
    """Book capacity for the head, or for a small claim that may pass it.

    None when neither may start. The lease returned has its capacity booked and
    its row still WAITING; the caller claims or refunds it.
    """
    if _book_capacity_for(session, head):
        return head
    passing = next_to_pass(session, head)
    if passing is not None and _book_capacity_for(session, passing, ahead_of=head):
        return passing
    return None


def _refresh_stale_host_load(session: Session) -> None:
    """Re-measure the host before judging a waiter by a load reading gone stale.

    The reaper re-measures every sweep while anything is on the board, but it
    returns early on an idle ledger, so the first claim after a quiet hour would
    otherwise be judged by the load of an hour ago. Reading it is in-process
    (cpu tick counters, `sysctlbyname`), so this costs a row write and at most
    a two-second sample (usually none), not a fork.
    Only a measured ceiling carries a load reading; an override has none.
    """
    if not settings.host_load_aware:
        return
    pool = load_pool(session, CapacityPool.HOST)
    if pool.ceiling_source not in (DockerCeilingSource.PROBE, DockerCeilingSource.STALE_PROBE):
        return
    probed = as_utc(pool.probed_at)
    if (
        probed is not None
        and (_now() - probed).total_seconds() < settings.host_load_max_age_seconds
    ):
        return
    refresh_ceiling(session, pool_name=CapacityPool.HOST)


def _head_waiter(session: Session) -> DockerLease | None:
    """The front of the line as it stands now, not as a cached read had it.

    The pool and the queue move under this session whenever anything else
    grants or releases; a promotion decided from a cached read would compare
    against state that no longer exists.

    A sweep whose repository already has one holding or ahead is passed over,
    not waited behind (`sweep_limit`), so this reads the whole line — tens of
    rows at the deepest it has been — and takes the first that rule lets through.
    """
    session.expire_all()
    return first_grantable(session, _waiters(session))


def _claim_promotion(session: Session, lease: DockerLease) -> bool:
    """Grant one waiter, or report that a peer got there first.

    The `status == WAITING` predicate is the compare-and-set: exactly one drain
    can move a given row out of the queue, so the capacity already booked either
    belongs to this promotion or is handed straight back. Everything a granted
    lease needs is written in the same statement, so no observer can see a HELD
    row with no expiry.
    """
    now = _now()
    result = session.exec(
        update(DockerLease)
        .where(DockerLease.id == lease.id)
        .where(DockerLease.status == DockerLeaseStatus.WAITING)
        .values(
            status=DockerLeaseStatus.HELD,
            granted_at=now,
            last_renewed_at=now,
            expires_at=now + timedelta(seconds=lease.ttl_seconds),
            position=0,
        )
        .execution_options(synchronize_session=False)
    )
    session.commit()
    return bool(result.rowcount == 1)


def _book_capacity_for(
    session: Session, lease: DockerLease, *, ahead_of: DockerLease | None = None
) -> bool:
    """Book this lease's price against the pool, retrying only real contention.

    A failed conditional UPDATE means either "the pool moved under this read" or
    "it is genuinely full". Re-reading and re-testing the *numbers* answers that
    directly; the revision counter alone cannot, because it moves for reasons
    that have nothing to do with whether this claim fits.

    A lease charged to two pools books both in one transaction: a miss on the
    second rolls back the first, so no observer sees the docker pool booked for
    a claim the host pool refused.

    `ahead_of` is the blocked head this lease would pass. Whether it may is asked
    after the revision is read, so a booking that changes the answer also fails
    the compare-and-set: two drains cannot each pass the last claim that fits.
    """
    pools = CHARGED_POOLS[lease.pool]
    deadline = time.monotonic() + CLAIM_CONTENTION_BUDGET_SECONDS
    while True:
        session.expire_all()
        # Every row read (and lazily created, which commits) before the first
        # UPDATE, so nothing commits half a booking.
        rows = {pool: load_pool(session, pool) for pool in pools}
        revisions = {pool: row.revision for pool, row in rows.items()}
        gated = {pool: load_gate_cpus(pool, row, lease) > 0 for pool, row in rows.items()}
        if ahead_of is not None and not may_pass_now(
            session, rows[CapacityPool.HOST], head=ahead_of, claim=lease
        ):
            session.commit()  # end the read this answer came from
            return False
        if all(
            claim_pool_capacity(
                session,
                pool_id=POOL_ROW_IDS[pool],
                cpus=lease.cpus,
                memory_mb=lease.memory_mb,
                revision=revisions[pool],
                count=booked(lease).count,
                load_gate=gated[pool],
                count_overuse=pool is CapacityPool.HOST,
            )
            for pool in pools
        ):
            session.commit()
            return True
        session.rollback()
        session.expire_all()
        if any(shortfalls(pool, load_pool(session, pool), lease) for pool in pools):
            return False  # full, not contended — retrying would only spin
        if time.monotonic() >= deadline:
            # Contended past the budget with room still showing: queue rather
            # than spin, and say so — this is the one path that can queue a
            # claim that fit, and it must not look like "full".
            logger.warning(
                "Docker lease %s lost the pool revision race for %.0fs while capacity fit; "
                "queued under contention",
                lease.id,
                CLAIM_CONTENTION_BUDGET_SECONDS,
            )
            return False


def held_for_run(
    session: Session,
    *,
    pool: CapacityPool,
    agent_run_id: str | None,
    orchestration_run_id: str | None,
    holder_kind: DockerHolderKind,
) -> DockerLease | None:
    """A lease of this *kind* that this run already holds in this pool, if any.

    `holder_kind` is not optional, and narrowing by it is the point.
    `run_capacity` stamps every agent-run host lease with its orchestration's id
    as well as its own, so a claim carrying only the orchestration id — the
    run-scoped parent of lg-machine-resource-1923 — used to match a straggling
    0.25-cpu AGENT_RUN lease and be handed it back as "the lease this run already
    holds". The wrong row is the small half of that: gate children would then
    draw cover from a grant a different code path (`RUN_COMPLETED`) releases
    while they are still running, taking their cover with it.
    """
    if not agent_run_id and not orchestration_run_id:
        return None
    statement = select(DockerLease).where(
        DockerLease.status.in_(OCCUPYING),
        DockerLease.pool == pool,
        DockerLease.holder_kind == holder_kind,
        col(DockerLease.parent_lease_id).is_(None),
    )
    if agent_run_id:
        statement = statement.where(DockerLease.agent_run_id == agent_run_id)
    else:
        statement = statement.where(DockerLease.orchestration_run_id == orchestration_run_id)
    return session.exec(statement).first()


def reserve(
    session: Session,
    *,
    holder_label: str,
    footprint: DockerFootprint = DockerFootprint.CUSTOM,
    cpus: float = 0.0,
    memory_mb: int = 0,
    ttl_seconds: int | None = None,
    expected_seconds: int | None = None,
    holder_kind: DockerHolderKind = DockerHolderKind.AD_HOC,
    agent_run_id: str | None = None,
    orchestration_run_id: str | None = None,
    ticket_id: str | None = None,
    workspace_id: str | None = None,
    holder_pid: int | None = None,
    launcher_pid: int | None = None,
    pool: CapacityPool = CapacityPool.DOCKER,
    takes_slot: bool = True,
    capacity_class: CapacityClass = CapacityClass.ORDINARY,
    repo_key: str = "",
    priority_reason: str = "",
    invoke: DockerInvoke = run_docker,
) -> DockerReservation:
    """Claim capacity in `pool`, take a place in line, or be told why neither.

    Refusals are returned, not raised, and each carries an `error_kind` — an
    agent that cannot tell "wait your turn" from "this will never fit" will do
    the wrong one of the two.

    A `priority_reason` puts a new waiter in the priority tier, ahead of every
    normal waiter and behind earlier priority ones; it never preempts a holder.
    A retried priority reservation that finds its pending duplicate keeps the
    place that duplicate already has.

    `expected_seconds` is how long the work should take. It is shown when passed
    and limits nothing; left out, recent runs of the same work supply it.
    """
    priority_reason = priority_reason.strip()
    if not settings.docker_capacity_enabled:
        return DockerReservation(
            state=DockerGrantState.REJECTED,
            error_kind=REJECT_DISABLED,
            message="The docker capacity ledger is disabled; nothing is being tracked.",
        )

    price_cpus, price_memory = resolve_weights(footprint, cpus=cpus, memory_mb=memory_mb)

    for charged in CHARGED_POOLS[pool]:
        refusal = ceiling_refusal(
            session, charged, cpus=price_cpus, memory_mb=price_memory, invoke=invoke
        )
        if refusal is not None:
            return refusal

    pending = _pending_duplicate(
        session,
        pool=pool,
        holder_label=holder_label,
        cpus=price_cpus,
        memory_mb=price_memory,
        agent_run_id=agent_run_id,
        orchestration_run_id=orchestration_run_id,
    )
    if pending is not None:
        # A caller that retries `reserve` must get its place in line back, not a
        # second one. `queue_lanes.add_to_lane` learned this the expensive way:
        # three retries produced three entries, and one of them dispatched an
        # agent against a stage that had finished 26 minutes earlier. Here the
        # damage is quieter and worse — duplicate waiters hold positions ahead
        # of real work and, being head-of-line, block it.
        return _queued_reservation(session, pending, reused=True)

    existing = held_for_run(
        session,
        pool=pool,
        agent_run_id=agent_run_id,
        orchestration_run_id=orchestration_run_id,
        holder_kind=holder_kind,
    )
    if existing is not None:
        return DockerReservation(
            state=DockerGrantState.GRANTED,
            lease_id=existing.id,
            cpus=existing.cpus,
            memory_mb=existing.memory_mb,
            expires_at=as_utc(existing.expires_at),
            message=f"This run already holds lease {existing.id}.",
            reused=True,
            _session=session,
        )

    ttl = _clamp_ttl(ttl_seconds)
    expected = expected_time(
        session,
        pool=pool,
        label=holder_label,
        stated=expected_seconds,
        standing=holder_kind in STANDING_KINDS and not takes_slot,
    )
    lease = DockerLease(
        expected_seconds=expected.seconds,
        expected_from_history=expected.from_history,
        status=DockerLeaseStatus.WAITING,
        holder_kind=holder_kind,
        holder_label=holder_label,
        agent_run_id=agent_run_id,
        orchestration_run_id=orchestration_run_id,
        ticket_id=ticket_id,
        workspace_id=workspace_id,
        holder_pid=holder_pid,
        launcher_pid=launcher_pid,
        pool=pool,
        takes_slot=takes_slot,
        capacity_class=capacity_class,
        repo_key=repo_key,
        footprint=footprint,
        cpus=price_cpus,
        memory_mb=price_memory,
        position=(
            priority_position(take_position(session)) if priority_reason else take_position(session)
        ),
        priority_reason=priority_reason,
        prioritized_at=_now() if priority_reason else None,
        ttl_seconds=ttl,
    )
    session.add(lease)
    session.commit()

    drain_waiters(session)
    # Another claimant's drain may have promoted this lease between the insert
    # and here. Expiring first means the answer reflects that rather than this
    # session's pre-drain snapshot — a caller told "queued" while it in fact
    # holds the lease will sit and poll for something it already has.
    session.expire_all()
    session.refresh(lease)

    if lease.status is DockerLeaseStatus.HELD:
        return DockerReservation(
            state=DockerGrantState.GRANTED,
            lease_id=lease.id,
            cpus=lease.cpus,
            memory_mb=lease.memory_mb,
            expires_at=as_utc(lease.expires_at),
            message=f"Granted {lease.cpus} cpus / {lease.memory_mb} MB.",
            _session=session,
        )

    return _queued_reservation(session, lease)


def ceiling_refusal(
    session: Session,
    pool: CapacityPool,
    *,
    cpus: float,
    memory_mb: int,
    invoke: DockerInvoke,
) -> DockerReservation | None:
    """Why `pool` can never grant this claim, or None when it might."""
    ceiling = pool_ceiling(load_pool(session, pool))
    if not ceiling.known:
        ceiling = refresh_ceiling(session, pool_name=pool, invoke=invoke)
    if not ceiling.known:
        # Fail closed. A ledger that admits freely because it cannot see the
        # machine is worse than one that says it cannot see the machine.
        return DockerReservation(
            state=DockerGrantState.REJECTED,
            error_kind=(
                REJECT_HOST_UNAVAILABLE if pool is CapacityPool.HOST else REJECT_DOCKER_UNAVAILABLE
            ),
            message=(
                f"Cannot measure {pool.value} capacity, so nothing can be booked: {ceiling.error}"
            ),
        )

    if cpus > ceiling.cpus or memory_mb > ceiling.memory_mb or ceiling.leases < 1:
        # Refused rather than queued: parking a claim that can never be granted
        # would block the head of the line for everything behind it, forever.
        return DockerReservation(
            state=DockerGrantState.REJECTED,
            error_kind=REJECT_EXCEEDS_CAPACITY,
            cpus=cpus,
            memory_mb=memory_mb,
            message=(
                f"A claim of {cpus} cpus / {memory_mb} MB exceeds the whole {pool.value} "
                f"ceiling ({ceiling.cpus} cpus / {ceiling.memory_mb} MB, "
                f"{ceiling.leases} leases)."
            ),
        )
    return None


def _pending_duplicate(
    session: Session,
    *,
    pool: CapacityPool,
    holder_label: str,
    cpus: float,
    memory_mb: int,
    agent_run_id: str | None,
    orchestration_run_id: str | None,
) -> DockerLease | None:
    """A waiter this same request already put in the queue, if there is one.

    Identity is the run when there is one, and otherwise the label together with
    the exact price. Two genuinely separate ad-hoc stacks that want to queue at
    once must therefore differ in label — which is the right way round, because
    the label is what an operator reads off the board to decide what to go and
    stop, and two indistinguishable entries are already a problem there.
    """
    statement = select(DockerLease).where(
        DockerLease.status == DockerLeaseStatus.WAITING, DockerLease.pool == pool
    )
    if agent_run_id:
        statement = statement.where(DockerLease.agent_run_id == agent_run_id)
    elif orchestration_run_id:
        statement = statement.where(DockerLease.orchestration_run_id == orchestration_run_id)
    else:
        statement = statement.where(
            DockerLease.holder_label == holder_label,
            DockerLease.cpus == cpus,
            DockerLease.memory_mb == memory_mb,
        )
    return session.exec(statement.order_by(col(DockerLease.position))).first()


def _queued_reservation(
    session: Session, lease: DockerLease, *, reused: bool = False
) -> DockerReservation:
    """The reply for a claim that is waiting its turn, with what to do next."""
    ahead = sum(1 for other in _waiters(session) if other.position < lease.position)
    estimate = estimate_waits(session).get(lease.id, UNKNOWN_WAIT)
    already = " already" if reused else ""
    wait_note = _wait_note(estimate)
    return DockerReservation(
        state=DockerGrantState.QUEUED,
        lease_id=lease.id,
        position=lease.position,
        ahead=ahead,
        cpus=lease.cpus,
        memory_mb=lease.memory_mb,
        estimate=estimate,
        poll_after_seconds=poll_interval_for(estimate),
        message=(
            f"{lease.pool.value.capitalize()} capacity is full. This claim is{already} "
            f"queued at place {ahead + 1} in line.{wait_note} "
            "Waiting is not a failure — poll for this lease rather than reserving again."
        ),
        reused=reused,
        _session=session,
    )


def _wait_note(estimate: WaitEstimate) -> str:
    """One sentence saying how long, and how much the number is worth."""
    if estimate.seconds is None:
        return " Nothing on record can predict the wait yet."
    if estimate.basis is DockerWaitBasis.TTL_BOUND:
        return (
            f" No history yet, so {estimate.describe()} — the holder's "
            "remaining TTL, which it will probably beat."
        )
    return f" Expected to start in {estimate.describe()}."


def _clamp_ttl(ttl_seconds: int | None) -> int:
    requested = settings.docker_lease_ttl_seconds if ttl_seconds is None else ttl_seconds
    return max(1, min(int(requested), settings.docker_lease_max_ttl_seconds))


def renew_lease(
    session: Session, lease_id: str, *, ttl_seconds: int | None = None
) -> datetime | None:
    """Push a held lease's expiry out. Returns None when there is nothing to renew.

    None rather than an exception because the common cause is a lease the
    reaper already settled, which the caller has to handle either way — and it
    is distinguishable from success, which is what the rule actually requires.
    """
    lease = session.get(DockerLease, lease_id)
    if lease is None or lease.status not in OCCUPYING:
        return None
    now = _now()
    if ttl_seconds is not None:
        lease.ttl_seconds = _clamp_ttl(ttl_seconds)
    lease.last_renewed_at = now
    lease.expires_at = now + timedelta(seconds=lease.ttl_seconds)
    # A renewal is evidence the holder is alive, which is exactly what an
    # orphaned lease was missing. Let it back into the normal lifecycle.
    if lease.status is DockerLeaseStatus.ORPHANED:
        lease.status = DockerLeaseStatus.HELD
    session.add(lease)
    session.commit()
    return as_utc(lease.expires_at)


def release_lease(
    session: Session,
    lease_id: str,
    *,
    reason: DockerLeaseEndReason = DockerLeaseEndReason.RELEASED,
    drain: bool = True,
) -> bool:
    """Hand capacity back and start whatever was waiting for it.

    Idempotent, and deliberately so: a lease the reaper has already settled must
    not be settled again, or the pool is decremented twice and admission runs
    past its own ceiling. Returns whether this call was the one that ended it.

    `drain=False` is for a caller releasing several leases in one pass: it wants
    one promotion at the end, and it wants to *see* what that promotion did. A
    drain here would promote waiters into a list the caller never receives, and
    the sweep would then report having promoted nothing while having promoted
    something — a report that is wrong in the quiet direction.
    """
    lease = session.get(DockerLease, lease_id)
    if lease is None:
        return False
    if lease.status not in OCCUPYING:
        if lease.status is not DockerLeaseStatus.WAITING:
            return False
        lease.status = DockerLeaseStatus.RELEASED
        lease.released_at = _now()
        lease.end_reason = reason
        lease.position = 0
        session.add(lease)
        session.commit()
        return True

    # Children first: a child draws on this grant, and must not hold capacity a
    # moment longer than the thing it runs inside.
    for child in session.exec(
        select(DockerLease).where(
            DockerLease.parent_lease_id == lease.id, DockerLease.status.in_(OCCUPYING)
        )
    ).all():
        release_lease(session, child.id, reason=DockerLeaseEndReason.PARENT_RELEASED, drain=False)

    lease.status = DockerLeaseStatus.RELEASED
    lease.released_at = _now()
    lease.end_reason = reason
    session.add(lease)
    _return_capacity(session, lease)
    if lease.parent_lease_id:
        _return_cover(session, lease)
    session.commit()

    if drain:
        drain_waiters(session)
    return True


class UnknownLease(LookupError):
    """No lease has this id."""


def force_release_lease(session: Session, lease_id: str, *, reason: str) -> bool:
    """An operator ending a lease: a holder's grant, or a waiter's place in line.

    The board and `loregarden_force_release_docker_lease` both come here, so the
    two cannot disagree about what "force release" leaves behind. The reason is
    kept on the row; a lease already settled keeps the note it ended with.
    Returns whether this call was the one that ended it.
    """
    lease = session.get(DockerLease, lease_id)
    if lease is None:
        raise UnknownLease(lease_id)
    if lease.status is DockerLeaseStatus.WAITING or lease.status in OCCUPYING:
        lease.note = f"force-released: {reason}"
        session.add(lease)
        session.commit()
    return release_lease(session, lease_id, reason=DockerLeaseEndReason.FORCE_RELEASED)


def _return_cover(session: Session, child: DockerLease) -> None:
    """Hand a child's covered share back to its parent's allotment, clamped at zero."""
    session.exec(
        update(DockerLease)
        .where(DockerLease.id == child.parent_lease_id)
        .values(
            child_covered_cpus=_at_least_zero(DockerLease.child_covered_cpus - child.covered_cpus),
            child_covered_memory_mb=_at_least_zero(
                DockerLease.child_covered_memory_mb - child.covered_memory_mb
            ),
        )
        .execution_options(synchronize_session=False)
    )


def holder_gone(lease: DockerLease) -> bool:
    """Whether the work this lease covers is gone. Decisive, and free.

    For an ordinary lease that is its holder's pid. For one held by work inside
    the serving process it cannot be: `holder_pid` is the server's own and is
    alive for as long as loregarden is up, so a lease whose work ended without
    releasing would sit `held` until the TTL (lg-carry-product-3343). Such a
    lease promises a renew instead, and the promise — never the server's
    liveness — is what answers here.
    """
    if lease.heartbeat_bound_seconds is not None:
        return heartbeat_stale(lease)
    return lease.holder_pid is not None and not pid_alive(lease.holder_pid)


def launcher_dead(lease: DockerLease) -> bool:
    """Whether the command this lease is *for* has exited while the asker polls on.

    A waiter inside a pre-push hook whose `git push` was killed keeps a faithful
    poll going for a grant nothing will ever consume, so neither `holder_gone`
    nor the poll TTL can see it (lg-carry-product-3338). A lease that recorded
    no launcher is never judged here: None means "could not be read", not "gone".
    """
    return launcher_gone(lease.launcher_pid)


def reclaim_dead_holders(session: Session) -> list[str]:
    """Release every occupying lease whose holder process is gone. Returns their ids.

    The reaper's first rule, run by a waiter on each poll. The reaper itself
    runs on the reconcile timer, and a landing inside that sweep is the waiter:
    it waited its whole 30-minute budget behind a server worker the restart had
    killed, because the step that would have freed the lease could not run
    until the wait ended.
    """
    occupying = session.exec(
        select(DockerLease).where(
            col(DockerLease.status).in_(OCCUPYING), col(DockerLease.holder_pid).is_not(None)
        )
    ).all()
    dead = [lease for lease in occupying if holder_gone(lease)]
    for lease in dead:
        # Two facts, kept apart on the row: a holder that exited, and in-server
        # work that stopped renewing. They mean different things to whoever
        # reads the board, and only the second one has no process to look for.
        reason = (
            DockerLeaseEndReason.HEARTBEAT_STALE
            if lease.heartbeat_bound_seconds is not None
            else DockerLeaseEndReason.PID_GONE
        )
        release_lease(session, lease.id, reason=reason, drain=False)
    ids = [lease.id for lease in dead]
    if ids:
        logger.warning("Reclaimed %d lease(s) whose held work is gone: %s", len(ids), ids)
    return ids
