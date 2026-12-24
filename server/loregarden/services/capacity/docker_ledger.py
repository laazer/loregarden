"""Primitives every layer of the docker capacity ledger needs.

Extracted to break a real cycle rather than to dodge one: `docker_leases` needs
`docker_wait_estimate` to tell a queued caller when it will start, and the
estimator needs the pool and the lease vocabulary to work that out. Both sit
above this module, and neither imports the other's internals.

Nothing here decides anything. It is the shared reading of what a lease *is* —
which statuses occupy capacity, where the pool row lives, and how to read a
timestamp back out of SQLite.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from loregarden.config import settings
from loregarden.core.timestamps import as_utc as _as_utc_aware
from loregarden.models.domain import (
    CapacityPool,
    CapacityResource,
    DockerCapacityPool,
    DockerLease,
    DockerLeaseStatus,
)
from loregarden.models.domain.docker_tables import POOL_ROW_IDS
from loregarden.services.capacity.docker_capacity import Ceiling
from loregarden.services.capacity.host_pressure import LOAD_CEILING_PER_CPU
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Statuses that count against the ceiling. `ORPHANED` is included on purpose:
#: its containers are confirmed to still be running, so the machine really is
#: that busy, and freeing it would over-book a box that is genuinely loaded.
OCCUPYING = (DockerLeaseStatus.HELD, DockerLeaseStatus.ORPHANED)

#: How long a lease held by work inside the serving process may go unrenewed
#: before `heartbeat_stale` reports it. Well under the shortest gate TTL (900s)
#: and a sixteenth of the 1800s a queued publish would otherwise serve behind
#: such a lease; well above the renew interval
#: (`capacity_heartbeat.HEARTBEAT_INTERVAL_SECONDS`), so one missed write — a
#: locked database, a slow sample — costs nothing.
HEARTBEAT_BOUND_SECONDS = 120

#: How far below the normal line the priority tier sits. Normal positions are
#: tickets from a counter starting near zero; a prioritized waiter takes a fresh
#: ticket from the same counter and is placed this far below it. Every priority
#: position is therefore below every normal one, and priority waiters keep the
#: order they were prioritized in. 2**40 tickets is centuries of claims.
PRIORITY_BAND = 1 << 40


def priority_position(ticket: int) -> int:
    """Where a waiter holding counter `ticket` stands once it is prioritized."""
    return ticket - PRIORITY_BAND


#: The pools a claim is booked against. Docker containers run on the host, so a
#: docker claim spends both; a host claim (a test suite) spends the host alone.
CHARGED_POOLS: dict[CapacityPool, tuple[CapacityPool, ...]] = {
    CapacityPool.DOCKER: (CapacityPool.DOCKER, CapacityPool.HOST),
    CapacityPool.HOST: (CapacityPool.HOST,),
}

#: The inverse: which lease pools each pool is charged by.
CHARGED_BY: dict[CapacityPool, tuple[CapacityPool, ...]] = {
    pool: tuple(claim for claim, charged in CHARGED_POOLS.items() if pool in charged)
    for pool in CapacityPool
}

#: The stored `container_names_json` payload, validated rather than
#: hand-inspected. It is written by this process, but it is still a blob coming
#: back out of a text column, and `isinstance(parsed, list)` is a schema check
#: written by hand — the thing the organization gate exists to stop.
_CONTAINER_NAMES = TypeAdapter(list[str])


@dataclass(frozen=True)
class Booking:
    """What a lease is charged against each pool it touches."""

    cpus: float
    memory_mb: int
    count: int


def booked(lease: DockerLease) -> Booking:
    """A lease's price less what its parent's grant covered.

    A top-level lease books its whole price. A child books only the excess over
    its parent's unused allotment. Either takes a lease-count slot only when
    `takes_slot` says so — a child runs inside its parent's slot, and an agent
    run's standing claim takes none.
    """
    return Booking(
        cpus=lease.cpus - lease.covered_cpus,
        memory_mb=lease.memory_mb - lease.covered_memory_mb,
        count=1 if lease.takes_slot else 0,
    )


@dataclass(frozen=True)
class Shortfall:
    """One way a claim does not fit in one pool: what it needs, and what is free."""

    pool: CapacityPool
    resource: CapacityResource
    needed: float
    free: float
    #: Busy cores outside the ledger counted as held for this claim
    #: (`load_gate_cpus`), so `free` can be below ceiling - in_use. Without it a
    #: board reading "5 available" beside "0 free" has no explanation.
    outside_load: float = 0.0

    def as_dict(self) -> dict:
        return {
            "pool": self.pool.value,
            "resource": self.resource.value,
            "needed": self.needed,
            "free": self.free,
            "outside_load": self.outside_load,
        }


def load_gate_cpus(
    name: CapacityPool,
    pool: DockerCapacityPool,
    lease: DockerLease,
    *,
    now: datetime | None = None,
) -> float:
    """Outside load that holds `lease` back in `pool`, or 0 where none does.

    The rule is `host_capacity`'s (its docstring has the reasoning and the
    prior art): only the host pool, only a claim of at least
    `host_load_gate_min_cpus`, only while the ledger already holds something,
    and only for the first `host_load_patience_seconds` of the claim's wait.
    One function, so the drain's booking and the board's "N free" cannot
    disagree about whether load counted.
    """
    if name is not CapacityPool.HOST:
        return 0.0
    patience = load_patience_seconds(
        lease,
        external_cpus=pool.external_cpus,
        held_cpus=pool.held_cpus,
        load_per_cpu=pool.host_load_per_cpu,
        now=now or datetime.now(timezone.utc),
    )
    return pool.external_cpus if patience > 0 else 0.0


def overuse_gate_cpus(name: CapacityPool, pool: DockerCapacityPool) -> float:
    """CPU held agent runs use beyond their bookings, which every top-level host
    claim counts as held; 0 outside the host pool.

    No patience, unlike `load_gate_cpus`: this is the ledger's own holders running
    past what they booked (an agent's serial suite, its lint), measured by
    `agent_overuse`, not a browser the ledger cannot ask to wait.
    """
    return pool.overuse_cpus if name is CapacityPool.HOST else 0.0


def load_patience_seconds(
    lease: DockerLease,
    *,
    external_cpus: float,
    held_cpus: float,
    now: datetime,
    load_per_cpu: float = 0.0,
) -> float:
    """How much longer outside load counts against `lease`; 0 once it does not.

    Takes the figures rather than the pool so the wait estimate can ask it of a
    pool projected forward, and no estimate disagrees with the drain about when
    a claim stops being held back.

    The patience is the base `host_load_patience_seconds` times
    `patience_factor(load_per_cpu)`. A flat ten minutes made the escape the
    normal route on this box: 2026-12-07..14, 480 of 1,999 host claims of a cpu
    or more waited past it, and the host load as they ended averaged 4-7 per
    cpu, two to three times `LOAD_CEILING_PER_CPU`. They were admitted into
    that, and lg-carry-product-817's publish cut failed two wall-clock test
    budgets three times running at 16 per cpu.
    """
    if not settings.host_load_aware or external_cpus <= 0 or held_cpus <= 0:
        return 0.0
    if lease.cpus < settings.host_load_gate_min_cpus:
        return 0.0
    requested = as_utc(lease.requested_at)
    waited = (now - requested).total_seconds() if requested else 0.0
    patience = settings.host_load_patience_seconds * patience_factor(load_per_cpu)
    return max(0.0, patience - waited)


def patience_factor(load_per_cpu: float) -> float:
    """How many base patiences outside load holds a claim back at `load_per_cpu`.

    1 at or under `LOAD_CEILING_PER_CPU` (and for an unmeasured 0), rising with
    how far past it the host is, to `host_load_patience_max_factor`. The load
    average rather than busy cores because it is the only reading that goes
    past "every core busy"; on its own it overstates on macOS (I/O waits), but
    here it only sizes a wait that busy cores already decided to impose.
    """
    if load_per_cpu <= LOAD_CEILING_PER_CPU:
        return 1.0
    return min(settings.host_load_patience_max_factor, load_per_cpu / LOAD_CEILING_PER_CPU)


def shortfalls(
    name: CapacityPool,
    pool: DockerCapacityPool,
    lease: DockerLease,
    *,
    now: datetime | None = None,
) -> list[Shortfall]:
    """Every dimension `lease` does not fit in `pool`; empty when it fits.

    Admission's own test, so the board's "waiting for 4 cpus, 3 free" is the
    reason the drain is holding the claim back, not a second opinion of it.
    Outside load that holds the claim back (`load_gate_cpus`) counts as held.
    """
    load = load_gate_cpus(name, pool, lease, now=now) + overuse_gate_cpus(name, pool)
    checks = (
        (CapacityResource.CPUS, lease.cpus, pool.held_cpus, load, pool.ceiling_cpus),
        (
            CapacityResource.MEMORY_MB,
            lease.memory_mb,
            pool.held_memory_mb,
            0.0,
            pool.ceiling_memory_mb,
        ),
        (CapacityResource.SLOTS, booked(lease).count, pool.held_count, 0.0, pool.ceiling_leases),
    )
    return [
        Shortfall(
            pool=name,
            resource=resource,
            needed=needed,
            free=max(0, round(ceiling - held - outside, 2)),
            outside_load=outside,
        )
        for resource, needed, held, outside, ceiling in checks
        if held + outside + needed > ceiling
    ]


def in_server_hold(lease: DockerLease) -> bool:
    """Whether this lease names the serving process itself as its holder.

    A gate run or a land verification driven over MCP runs in a uvicorn worker
    and stamps `holder_pid` with `os.getpid()`, which is alive for as long as
    loregarden is up. `holder_gone` can therefore never free such a lease, so it
    promises a renew instead (`capacity/capacity_heartbeat.py`).
    """
    return lease.holder_pid is not None and lease.holder_pid == os.getpid()


def heartbeat_stale(lease: DockerLease, *, now: datetime | None = None) -> bool:
    """Whether a lease that promised a renew has stopped performing it.

    False for a lease that promised none: a null bound is "not judged by the
    renew", never "stale". Reading it the other way would reclaim every
    in-server lease written by a build older than the column, and over-booking
    the host is the one failure this ledger exists to prevent.
    """
    bound = lease.heartbeat_bound_seconds
    if bound is None:
        return False
    last = as_utc(lease.last_renewed_at) or as_utc(lease.granted_at) or as_utc(lease.requested_at)
    if last is None:
        return False
    return (now or datetime.now(timezone.utc)) - last > timedelta(seconds=bound)


def as_utc(stamp: datetime | None) -> datetime | None:
    """`core.timestamps.as_utc`, widened to accept a column that may be NULL.

    Every nullable timestamp on a lease — `granted_at`, `expires_at`,
    `released_at` — is read through here. SQLite hands back naive datetimes
    whatever went in, so comparing one against `datetime.now(timezone.utc)`
    raises rather than answering, and it would raise inside the reaper at
    exactly the moment the reaper is the thing keeping the pool honest.
    """
    return None if stamp is None else _as_utc_aware(stamp)


def last_seen_at(lease: DockerLease) -> datetime | None:
    """The last time a waiter showed it is still there: a served poll, a
    renewal, or the request itself.

    The abandonment sweep drops a waiter by this, and the board flags a stalled
    one by it, so the two read one clock and cannot disagree about who is gone.
    """
    seen = [
        stamp
        for stamp in (
            as_utc(lease.last_polled_at),
            as_utc(lease.last_renewed_at),
            as_utc(lease.requested_at),
        )
        if stamp is not None
    ]
    return max(seen) if seen else None


def container_names(lease: DockerLease) -> list[str]:
    """The container names a lease recorded, or none if the column is unreadable.

    Unreadable is logged, not swallowed: a lease whose names cannot be parsed is
    reaped on its clock as though it had bound nothing, and that is a decision
    somebody should be able to find afterwards.
    """
    try:
        return _CONTAINER_NAMES.validate_json(lease.container_names_json or "[]")
    except ValidationError:
        logger.warning(
            "Lease %s has an unreadable container_names_json (%r); treating it as "
            "naming no containers, which means it will be reaped on its TTL alone",
            lease.id,
            lease.container_names_json,
        )
        return []


def load_pool(session: Session, pool: CapacityPool = CapacityPool.DOCKER) -> DockerCapacityPool:
    """The pool's row, created on first use if the migration has not run yet.

    Lazy creation here is safe in a way it was NOT for `agent_slots`, and the
    difference is worth stating because the surface reads identically. That pool
    was keyed by `slot_number` with no unique constraint, so two threads
    initialising it each inserted a full set and the machine ran six agents
    against a limit of three. This row's identity is a constant primary key: two
    racers both inserting the same id means one insert and one integrity error,
    never two pools.

    The migration still seeds it, so a migrated database never reaches the
    fallback. It exists for the schema paths that skip migrations — `create_all`
    on a fresh database, and every test engine.
    """
    row_id = POOL_ROW_IDS[pool]
    row = session.get(DockerCapacityPool, row_id)
    if row is not None:
        return row

    session.add(DockerCapacityPool(id=row_id))
    try:
        session.commit()
    except IntegrityError:
        # The other half of "one insert and one integrity error": a racer
        # created the row first. Its row is the pool; read that one.
        session.rollback()
    row = session.get(DockerCapacityPool, row_id)
    if row is None:  # pragma: no cover — the insert above either lands or raises
        raise RuntimeError(f"could not create the docker_capacity_pool row {row_id!r}")
    return row


def read_pool(session: Session, pool: CapacityPool = CapacityPool.DOCKER) -> DockerCapacityPool:
    """The pool's row, for a read: an unsaved empty one where none exists yet,
    so reading the board creates nothing (`load_pool` creates it)."""
    row_id = POOL_ROW_IDS[pool]
    return session.get(DockerCapacityPool, row_id) or DockerCapacityPool(id=row_id)


def pool_ceiling(pool: DockerCapacityPool) -> Ceiling:
    return Ceiling(
        cpus=pool.ceiling_cpus,
        memory_mb=pool.ceiling_memory_mb,
        leases=pool.ceiling_leases,
        source=pool.ceiling_source,
        probed_at=pool.probed_at,
        error=pool.probe_error,
    )
