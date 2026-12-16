"""A lease held by work inside the server names a pid that cannot answer for it.

On 2026-12-14 23:50Z lease `1d878a0a` — `gates land-verify bbde8889017f ·
loregarden · lg-carry-product-817`, 3 cpus / 8192 MB — sat `held` with
`holder_pid` 9578, which was `uvicorn loregarden.main:app`. No pytest process
existed anywhere on the host and no land-verify worktree remained, so the work
was gone; the next cut of the same publish queued at place 2 behind it, and only
the TTL would have freed it 30 minutes later. A person cleared it by hand
(lg-carry-product-3343).

Acceptance criteria:

1. A lease covering work that runs inside the server is reclaimable: it carries
   a liveness signal the reaper can falsify — a renew the work performs, bounded
   well under the TTL.
2. `holder_gone` does not report alive merely because the server is alive.
3. An invariant detects the state and repairs it.
4. A cancelled or killed in-server land-verify frees its lease without waiting
   for the TTL.

The seam these are written around is the *renew*, never a patched clock alone: a
test that only moved time forward would pass against a lease nothing renews,
which is the state before this fix.
"""

from __future__ import annotations

import os
import threading
from datetime import timedelta

import pytest
from loregarden.models.domain import (
    CapacityPool,
    DockerFootprint,
    DockerGrantState,
    DockerHolderKind,
    DockerLease,
    DockerLeaseEndReason,
    DockerLeaseStatus,
    InvariantReentry,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import in_server_lease_invariant, reconciliation
from loregarden.services.capacity import docker_leases
from loregarden.services.capacity.capacity_heartbeat import InServerHeartbeat
from loregarden.services.capacity.docker_ledger import (
    HEARTBEAT_BOUND_SECONDS,
    heartbeat_stale,
    in_server_hold,
)
from loregarden.services.gates.gate_capacity import acquire_gate_capacity
from loregarden.services.in_server_lease_invariant import IN_SERVER_HOLDS_RENEW_OR_END
from sqlmodel import Session
from tests.factories import make_ticket, make_workspace
from tests.test_capacity_host_pool import _set_ceiling

#: The fixtures are built against the real clock, not a pinned one: the stale
#: reading is `now - last_renewed_at`, and a lease stamped relative to a frozen
#: NOW would be judged stale by the real `utcnow()` whatever the test meant.
#: Above macOS's PID_MAX of 99999: no process on this machine holds it.
OTHER_PID = 999_101


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="host", autouse=True)
def host_fixture(session):
    _set_ceiling(session, CapacityPool.HOST, cpus=8, memory_mb=16384, leases=4)


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path):
    workspace = make_workspace(session, slug="in-server-heartbeat")
    workspace.repo_path = str(tmp_path)
    session.add(workspace)
    session.commit()
    return workspace


@pytest.fixture(name="ticket")
def ticket_fixture(session, workspace):
    return make_ticket(session, workspace_id=workspace.id)


def _in_server_lease(session, *, bound: int | None, renewed_ago: timedelta) -> DockerLease:
    """A held lease stamped exactly as in-server work stamps one: this pid."""
    reservation = docker_leases.reserve(
        session,
        holder_label="gates land-verify bbde8889017f · loregarden · lg-carry-product-817",
        footprint=DockerFootprint.CUSTOM,
        pool=CapacityPool.HOST,
        holder_kind=DockerHolderKind.AD_HOC,
        cpus=3.0,
        memory_mb=8192,
        holder_pid=os.getpid(),
        ttl_seconds=1800,
    )
    assert reservation.granted
    lease = session.get(DockerLease, reservation.lease_id)
    now = utcnow()
    lease.heartbeat_bound_seconds = bound
    lease.last_renewed_at = now - renewed_ago
    lease.granted_at = now - renewed_ago
    lease.expires_at = now + timedelta(minutes=29)
    session.add(lease)
    session.commit()
    return lease


# ---- AC1: the lease carries a signal the reaper can falsify -------------


def test_a_gate_lease_promises_a_renew_before_its_commands_run(session, workspace, ticket) -> None:
    """The promise is on the row by the time `acquire_gate_capacity` returns.

    Read through the real acquire, not by constructing a lease: the defect was
    that an in-server lease carried nothing to judge it by, and a test that
    stamped the bound itself would say nothing about the writer.
    """
    lease_held = acquire_gate_capacity(
        session,
        DockerFootprint.HEAVY,
        ticket=ticket,
        workspace=workspace,
        transition="land-verify",
        ttl_seconds=1800,
    )
    try:
        lease = session.get(DockerLease, lease_held.lease_id)
        session.refresh(lease)
        assert in_server_hold(lease), "an in-server gate lease names the serving process"
        assert lease.heartbeat_bound_seconds == HEARTBEAT_BOUND_SECONDS
        assert lease.last_renewed_at is not None
        assert not heartbeat_stale(lease)
    finally:
        lease_held.release(session)


def test_the_heartbeat_stops_when_the_thread_doing_the_work_is_gone(session) -> None:
    """The renew watches the work's thread, so a dead worker stops renewing.

    This is what makes it a liveness signal rather than a keepalive: nothing had
    to call `stop()`, and no process remained to inspect.
    """
    lease = _in_server_lease(session, bound=None, renewed_ago=timedelta(0))
    worker = threading.Thread(target=lambda: None)
    worker.start()
    worker.join()

    heartbeat = InServerHeartbeat(
        lambda: Session(session.get_bind()), lease.id, interval=0.01, watch=worker
    )
    heartbeat.start()
    heartbeat._thread.join(timeout=5)

    assert not heartbeat._thread.is_alive(), "the renew stopped with the thread it watches"
    session.refresh(lease)
    assert lease.heartbeat_bound_seconds == HEARTBEAT_BOUND_SECONDS, (
        "the promise is still on the row, so the reaper judges it by the renew"
    )


def test_a_live_worker_keeps_its_grant_renewed(session) -> None:
    """One beat, with the watched thread alive: the lease is renewed, not dropped."""
    lease = _in_server_lease(session, bound=HEARTBEAT_BOUND_SECONDS, renewed_ago=timedelta(hours=1))
    stale_at = lease.last_renewed_at

    heartbeat = InServerHeartbeat(lambda: Session(session.get_bind()), lease.id)
    assert heartbeat.renew(), "a held lease renews"

    session.refresh(lease)
    assert lease.last_renewed_at != stale_at
    assert not heartbeat_stale(lease)


# ---- AC2: the server being up is not proof the work is -----------------


def test_holder_gone_reads_the_renew_for_an_in_server_hold_and_not_the_server(session) -> None:
    """`holder_pid` is this very process, and the verdict is still "gone"."""
    stale = _in_server_lease(
        session,
        bound=HEARTBEAT_BOUND_SECONDS,
        renewed_ago=timedelta(seconds=HEARTBEAT_BOUND_SECONDS + 60),
    )
    assert docker_leases.holder_gone(stale) is True


def test_a_lease_that_promised_no_renew_is_never_judged_stale(session) -> None:
    """Null is "not judged by the renew", never "gone".

    Every in-server lease written before the column reads back this way, and the
    other reading would over-book the host under live work on the first sweep.
    """
    unpromised = _in_server_lease(session, bound=None, renewed_ago=timedelta(hours=3))
    assert heartbeat_stale(unpromised) is False
    assert docker_leases.holder_gone(unpromised) is False


def test_an_ordinary_lease_is_still_judged_by_its_holder_pid(session) -> None:
    """The pid rule is untouched for a holder that is not this process."""
    lease = _in_server_lease(session, bound=None, renewed_ago=timedelta(0))
    lease.holder_pid = OTHER_PID
    session.add(lease)
    session.commit()
    assert in_server_hold(lease) is False
    assert docker_leases.holder_gone(lease) is True


# ---- AC4: freed without waiting for the TTL ---------------------------


def test_a_killed_in_server_land_verify_frees_its_lease_before_the_ttl(session) -> None:
    """The reaper's own rule, run by every waiter's poll, releases it.

    The lease expires 29 minutes from now, so nothing about the TTL can be what
    frees it.
    """
    stale = _in_server_lease(
        session,
        bound=HEARTBEAT_BOUND_SECONDS,
        renewed_ago=timedelta(seconds=HEARTBEAT_BOUND_SECONDS + 1),
    )

    reclaimed = docker_leases.reclaim_dead_holders(session)

    assert stale.id in reclaimed
    session.refresh(stale)
    assert stale.status is DockerLeaseStatus.RELEASED
    assert stale.end_reason is DockerLeaseEndReason.HEARTBEAT_STALE, (
        "a hold that stopped renewing and a holder process that exited are "
        "different facts on the board"
    )


def test_the_grant_goes_back_to_the_pool_so_the_next_claim_starts(session, workspace, ticket):
    """What the operator saw: a publish queued at place 2 behind a dead hold.

    The board is filled by the stale hold plus a second claim; the queued one is
    granted only because the stale hold was reclaimed.
    """
    _in_server_lease(
        session,
        bound=HEARTBEAT_BOUND_SECONDS,
        renewed_ago=timedelta(seconds=HEARTBEAT_BOUND_SECONDS + 1),
    )
    filler = docker_leases.reserve(
        session,
        holder_label="a live suite",
        footprint=DockerFootprint.CUSTOM,
        pool=CapacityPool.HOST,
        cpus=5.0,
        memory_mb=8192,
        holder_pid=OTHER_PID,
    )
    assert filler.granted
    queued = docker_leases.reserve(
        session,
        holder_label="the next cut of the publish",
        footprint=DockerFootprint.CUSTOM,
        pool=CapacityPool.HOST,
        cpus=3.0,
        memory_mb=8192,
        holder_pid=OTHER_PID,
    )
    assert queued.state is DockerGrantState.QUEUED, "the board is full while the hold stands"

    docker_leases.reclaim_dead_holders(session)
    docker_leases.drain_waiters(session)

    session.expire_all()
    promoted = session.get(DockerLease, queued.lease_id)
    assert promoted.status is DockerLeaseStatus.HELD, (
        "the place in line moved as soon as the dead hold was reclaimed"
    )


# ---- AC3: the invariant detects and repairs ---------------------------


def test_the_invariant_reclaims_a_hold_that_stopped_renewing(session) -> None:
    stale = _in_server_lease(
        session,
        bound=HEARTBEAT_BOUND_SECONDS,
        renewed_ago=timedelta(seconds=HEARTBEAT_BOUND_SECONDS + 1),
    )

    violations = in_server_lease_invariant.unfreeable_in_server_holds(session)
    assert [violation.subject_id for violation in violations] == [stale.id]
    assert "has not been renewed" in violations[0].detail

    repaired = in_server_lease_invariant.reclaim_stale_in_server_holds(session, violations)

    assert repaired == 1
    session.refresh(stale)
    assert stale.status is DockerLeaseStatus.RELEASED
    assert stale.end_reason is DockerLeaseEndReason.HEARTBEAT_STALE


def test_a_hold_that_promised_no_renew_is_reported_and_left_alone(session) -> None:
    """Reported, because no rule can free it; untouched, because nothing falsified it."""
    unpromised = _in_server_lease(session, bound=None, renewed_ago=timedelta(hours=3))

    violations = in_server_lease_invariant.unfreeable_in_server_holds(session)
    assert [violation.subject_id for violation in violations] == [unpromised.id]
    assert "promised no renew" in violations[0].detail

    repaired = in_server_lease_invariant.reclaim_stale_in_server_holds(session, violations)

    assert repaired == 0
    session.refresh(unpromised)
    assert unpromised.status is DockerLeaseStatus.HELD


def test_a_renewing_hold_is_no_violation(session) -> None:
    _in_server_lease(session, bound=HEARTBEAT_BOUND_SECONDS, renewed_ago=timedelta(seconds=10))
    assert in_server_lease_invariant.unfreeable_in_server_holds(session) == []


def test_a_runs_standing_claim_is_not_reported_as_unfreeable(session) -> None:
    """An ORCHESTRATION parent is freed by its run's own rule, not this one.

    Every live run holds one, with this process as `holder_pid` and no renew;
    reporting them here would file a violation for every run on the board.
    """
    lease = _in_server_lease(session, bound=None, renewed_ago=timedelta(hours=3))
    lease.holder_kind = DockerHolderKind.ORCHESTRATION
    session.add(lease)
    session.commit()

    assert in_server_lease_invariant.unfreeable_in_server_holds(session) == []


def test_the_invariant_is_registered_and_swept(session) -> None:
    assert IN_SERVER_HOLDS_RENEW_OR_END.reentry is InvariantReentry.EXPECTED
    assert IN_SERVER_HOLDS_RENEW_OR_END.expected_because
    swept = [step.invariant.name for step in reconciliation.PERIODIC_STEPS if step.invariant]
    assert IN_SERVER_HOLDS_RENEW_OR_END.name in swept
