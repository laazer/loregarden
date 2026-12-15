"""What held agent runs use past their bookings is booked as held (`agent_overuse`)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from loregarden.models.domain import (
    CapacityPool,
    DockerFootprint,
    DockerHolderKind,
    DockerLease,
    DockerLeaseStatus,
    ProcessState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.capacity import agent_overuse, docker_leases
from loregarden.services.capacity.agent_overuse import sample_agent_overuse, window_cpus
from loregarden.services.capacity.capacity_children import reserve_child
from loregarden.services.capacity.docker_ledger import load_pool
from sqlmodel import Session
from tests.test_capacity_child_leases import _runs
from tests.test_capacity_host_pool import _set_ceiling

ROOT = 41000
SUITE = 41001


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(autouse=True)
def _fresh_windows():
    agent_overuse._LAST.clear()
    yield
    agent_overuse._LAST.clear()


@pytest.fixture(name="host")
def host_fixture(session):
    _set_ceiling(session, CapacityPool.HOST, cpus=7, memory_mb=16384)


def _agent(session, *, pid: int = ROOT, identity: str = "agent-1"):
    """A held 0.25-cpu AGENT_RUN host lease on a real run whose agent is `pid`."""
    _orchestration, (run,) = _runs(session, 1)
    run.agent_pid = pid
    run.agent_pid_identity = identity
    session.add(run)
    session.commit()
    lease = docker_leases.reserve(
        session,
        holder_label="agent run backend_implementer · stage implement",
        footprint=DockerFootprint.CUSTOM,
        cpus=0.25,
        memory_mb=768,
        pool=CapacityPool.HOST,
        holder_kind=DockerHolderKind.AGENT_RUN,
        agent_run_id=run.id,
        takes_slot=False,
    )
    assert lease.granted
    return run, lease


def _table(root_cpu: float, suite_cpu: float | None):
    """The agent CLI at `root_cpu` seconds and, under it, a suite at `suite_cpu`."""
    table = {1: (0, 0.0, 1.0), ROOT: (1, root_cpu, 300.0)}
    if suite_cpu is not None:
        table[SUITE] = (ROOT, suite_cpu, 500.0)
    return table


def _sample(session, table, at: float, *, alive=ProcessState.ALIVE):
    return sample_agent_overuse(
        session, read_table=lambda: table, clock=lambda: at, alive=lambda _pid, _id: alive
    )


def _overuse(session) -> float:
    session.expire_all()
    return load_pool(session, CapacityPool.HOST).overuse_cpus


@pytest.mark.parametrize(
    ("previous", "now", "tree", "cores"),
    [
        (None, 30.0, {ROOT: 5.0}, None),
        ((0.0, {ROOT: 5.0, SUITE: 10.0}), 30.0, {ROOT: 8.0, SUITE: 37.0}, 1.0),
        # A pid first seen this pass counts its CPU, capped at the window.
        ((0.0, {ROOT: 5.0}), 30.0, {ROOT: 5.0, SUITE: 300.0}, 1.0),
        ((0.0, {ROOT: 5.0}), 30.0, {ROOT: 5.0, SUITE: 15.0}, 0.5),
        # A pid that left is simply not in the tree; nothing goes negative.
        ((0.0, {ROOT: 5.0, SUITE: 10.0}), 30.0, {ROOT: 5.0}, 0.0),
    ],
)
def test_a_window_is_the_cpu_the_tree_gained_over_the_wall_time(previous, now, tree, cores) -> None:
    assert window_cpus(previous, now, tree) == cores


def test_an_agent_running_a_suite_past_its_booking_is_booked_as_overuse(session, host) -> None:
    """0.69 cores of tmux-hosted agents ran outside any lease on 2026-12-14
    while the ledger counted 0.25 each."""
    _run, lease = _agent(session)
    revision = load_pool(session, CapacityPool.HOST).revision

    first = _sample(session, _table(5.0, 10.0), 0.0)
    second = _sample(session, _table(8.0, 70.0), 30.0)

    assert first.measured == {}, "the first pass has no window yet"
    assert second.measured == {lease.lease_id: 2.1}
    assert second.overuse_cpus == pytest.approx(1.85)
    assert _overuse(session) == pytest.approx(1.85)
    assert load_pool(session, CapacityPool.HOST).revision == revision + 1
    assert session.get(DockerLease, lease.lease_id).observed_cpus == 2.1


def test_what_a_nested_capacity_run_booked_is_not_counted_again(session, host) -> None:
    """A `capacity run` nested under the agent runs inside its tree and its excess
    is already held on the pool."""
    _run, lease = _agent(session)
    child = reserve_child(
        session,
        parent_lease_id=lease.lease_id,
        holder_label="agent suite",
        footprint=DockerFootprint.CUSTOM,
        cpus=2.5,
        memory_mb=512,
        pool=CapacityPool.HOST,
    )
    assert child.granted

    _sample(session, _table(5.0, 10.0), 0.0)
    result = _sample(session, _table(8.0, 70.0), 30.0)

    assert result.overuse_cpus == 0.0, "2.1 used; 0.25 granted + 2.25 excess booked"


def test_a_reused_pid_is_never_measured_as_the_agent(session, host) -> None:
    _agent(session)

    _sample(session, _table(5.0, 10.0), 0.0, alive=ProcessState.GONE)
    result = _sample(session, _table(8.0, 70.0), 30.0, alive=ProcessState.GONE)

    assert result.measured == {}
    assert _overuse(session) == 0.0


def test_a_pass_that_cannot_read_ps_leaves_the_figures_and_says_why(session, host) -> None:
    _agent(session)
    _sample(session, _table(5.0, 10.0), 0.0)
    _sample(session, _table(8.0, 70.0), 30.0)

    def broken():
        raise OSError("ps: timed out")

    result = sample_agent_overuse(session, read_table=broken, clock=lambda: 60.0)

    assert result.error == "ps: timed out"
    assert result.overuse_cpus == pytest.approx(1.85)
    assert _overuse(session) == pytest.approx(1.85), "not measured is not idle"


def test_overuse_ends_when_the_run_lets_go(session, host) -> None:
    _run, lease = _agent(session)
    _sample(session, _table(5.0, 10.0), 0.0)
    _sample(session, _table(8.0, 70.0), 30.0)

    docker_leases.release_lease(session, lease.lease_id)
    _sample(session, _table(8.0, 70.0), 60.0)

    assert _overuse(session) == 0.0
    assert agent_overuse._LAST == {}


def test_overuse_holds_back_a_heavy_claim_with_no_patience_to_wait_out(session, host) -> None:
    """Unlike outside load, overuse is the ledger's own holders: a claim that has
    waited past any patience is still judged against it."""
    _agent(session)
    _sample(session, _table(5.0, 10.0), 0.0)
    _sample(session, _table(8.0, 160.0), 30.0)  # 5.1 cores: 4.85 over the booking
    assert _overuse(session) == pytest.approx(4.85)

    waiter = docker_leases.reserve(
        session,
        holder_label="pre-push",
        footprint=DockerFootprint.CUSTOM,
        cpus=4.0,
        memory_mb=1024,
        pool=CapacityPool.HOST,
    )
    lease = session.get(DockerLease, waiter.lease_id)
    lease.requested_at = utcnow() - timedelta(hours=2)
    session.add(lease)
    session.commit()

    assert not waiter.granted
    assert docker_leases.drain_waiters(session) == []
    session.expire_all()
    assert session.get(DockerLease, waiter.lease_id).status is DockerLeaseStatus.WAITING
