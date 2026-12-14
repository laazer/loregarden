"""The host pool grants against what the machine has idle, not only its size.

On 2026-11-09 a suite granted "heavy" (4 of the host ceiling's 7 cpus) ran at load
average 41-72 on 10 cores: the window server, a browser and the dev server's
reloader used about 7 cores the ledger never saw. The properties:

- busy cores outside the ledger are measured beside the ceiling as cpu
  utilisation (busy fraction × cores), not the load average, without counting
  the ledger's own holders twice;
- an idle machine with a high load average (I/O-bound threads) holds nothing back;
- a failed load read counts the machine as busy, never as idle (fail closed);
- that load holds back a claim of a core or more while the ledger holds
  anything, and is ignored for small claims, for an empty ledger (make's `-l`
  rule) and after a claim's patience runs out, so it cannot starve the line;
- the board's shortfall names the same free figure the drain judged by, and
  says how much of the gap is outside load.
"""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import (
    CapacityPool,
    CapacityResource,
    DockerCeilingSource,
    DockerFootprint,
    DockerLease,
    DockerLeaseStatus,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.capacity import docker_board, docker_leases, docker_ledger, host_capacity
from loregarden.services.capacity.docker_capacity import Ceiling
from loregarden.services.capacity.docker_ledger import load_pool, shortfalls
from loregarden.services.capacity.host_capacity import CpuTicks
from sqlmodel import Session

_PROBED = Ceiling(cpus=7.0, memory_mb=48000, leases=6, source=DockerCeilingSource.PROBE)


def _load(value: float):
    return lambda: value


def _fails() -> float:
    raise OSError(22, "host_statistics failed")


# ---- measuring --------------------------------------------------------------


@pytest.mark.parametrize(
    ("busy", "held", "external"),
    [
        (0.9, 4.0, 5.0),  # 9 of 10 cores busy, 4 of them the ledger's own
        (1.0, 4.0, 6.0),  # a saturated machine
        (0.2, 4.0, 0.0),  # holders not using all they booked
        (0.35, 0.0, 3.5),
    ],
)
def test_outside_load_is_busy_cores_less_what_the_ledger_holds(busy, held, external) -> None:
    measured = host_capacity.external_cpus(
        ncpu=10, ceiling_cpus=7.0, held_cpus=held, read_load=_load(busy)
    )

    assert (measured.cpus, measured.error) == (external, "")


@pytest.mark.parametrize(
    ("reader", "cause"),
    [(_fails, "host_statistics failed"), (_load(-0.1), "-0.1"), (_load(1.5), "1.5")],
)
def test_an_unreadable_load_counts_the_machine_as_busy(reader, cause) -> None:
    measured = host_capacity.external_cpus(
        ncpu=10, ceiling_cpus=7.0, held_cpus=1.0, read_load=reader
    )

    assert measured.cpus == 7.0
    assert cause in measured.error


def test_the_load_average_does_not_drive_the_measurement() -> None:
    """2026-12-02: load average 12.95 on 10 cores read as 8 busy cores while
    `top` showed 62% idle. Only utilisation counts."""
    with mock.patch.object(host_capacity.os, "getloadavg", return_value=(12.95, 12.0, 11.0)):
        measured = host_capacity.external_cpus(
            ncpu=10, ceiling_cpus=7.0, held_cpus=2.0, read_load=_load(0.38)
        )

    assert measured.cpus == 1.8


# ---- sampling ----------------------------------------------------------------


class _Ticks:
    """Hands out canned snapshots in order, and counts the reads."""

    def __init__(self, *snapshots: CpuTicks) -> None:
        self.snapshots = list(snapshots)
        self.reads = 0

    def __call__(self) -> CpuTicks:
        self.reads += 1
        return self.snapshots.pop(0)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _sampler(ticks, clock: _Clock, *, modulus: int = 0):
    return host_capacity._BusySampler(  # noqa: SLF001 - the sampler is the unit under test
        read_ticks=ticks, clock=clock, sleep=clock.sleep, modulus=modulus
    )


def test_a_first_reading_waits_until_enough_ticks_have_passed() -> None:
    """Apple silicon publishes ticks in bursts: a few, then nothing for ~1s."""
    ticks = _Ticks(
        CpuTicks(busy=0, idle=0),
        CpuTicks(busy=0, idle=0),  # between bursts
        CpuTicks(busy=4, idle=8),  # a trickle, too few to mean anything
        CpuTicks(busy=304, idle=708),  # the burst
    )
    clock = _Clock()

    assert _sampler(ticks, clock)() == pytest.approx(304 / 1012)
    assert len(clock.slept) == 2 and ticks.reads == 4


def test_a_recent_reading_is_the_delta_since_the_last_without_waiting() -> None:
    ticks = _Ticks(
        CpuTicks(busy=0, idle=0), CpuTicks(busy=100, idle=200), CpuTicks(busy=1300, idle=500)
    )
    clock = _Clock()
    sample = _sampler(ticks, clock)
    sample()
    clock.now += 15  # the drain's re-measure interval

    assert sample() == pytest.approx(0.8)
    assert clock.slept == [] and ticks.reads == 3


def test_a_stale_previous_reading_is_not_averaged_over() -> None:
    ticks = _Ticks(
        CpuTicks(busy=0, idle=0),
        CpuTicks(busy=100, idle=900),  # an hour ago: 10% busy
        CpuTicks(busy=50000, idle=50000),
        CpuTicks(busy=50900, idle=50100),  # now: 90% busy
    )
    clock = _Clock()
    sample = _sampler(ticks, clock)
    sample()
    clock.now += 3600

    assert sample() == pytest.approx(0.9)


def test_counters_that_never_advance_fail_after_the_deadline() -> None:
    frozen = CpuTicks(busy=50, idle=50)
    clock = _Clock()
    sample = _sampler(lambda: frozen, clock)

    with pytest.raises(OSError, match="did not advance"):
        sample()
    assert sum(clock.slept) >= host_capacity._MAX_SAMPLE_SECONDS  # noqa: SLF001


def test_a_wrapped_32_bit_counter_is_read_as_the_ticks_that_passed() -> None:
    modulus = 1 << 32
    ticks = _Ticks(CpuTicks(busy=modulus - 100, idle=1000), CpuTicks(busy=300, idle=1600))

    assert _sampler(ticks, _Clock(), modulus=modulus)() == pytest.approx(0.4)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (CpuTicks(busy=50, idle=50), CpuTicks(busy=50, idle=50)),  # no time passed
        (CpuTicks(busy=50, idle=50), CpuTicks(busy=40, idle=60)),  # went backwards
    ],
)
def test_counters_that_did_not_advance_fail_rather_than_read_idle(before, after) -> None:
    with pytest.raises(OSError, match="did not advance"):
        host_capacity.busy_fraction(before, after)


def test_proc_stat_counts_iowait_as_idle_and_guest_time_once() -> None:
    text = "cpu  10 2 3 100 50 1 1 4 7 0\ncpu0 10 2 3 100 50 1 1 4 7 0\nintr 1\n"

    # busy = user 10 + nice 2 + system 3 + irq 1 + softirq 1 + steal 4;
    # idle = idle 100 + iowait 50; guest 7 is inside user already.
    assert host_capacity._proc_stat_ticks(text) == CpuTicks(busy=21, idle=150)  # noqa: SLF001


def test_proc_stat_without_a_cpu_line_is_a_failed_read() -> None:
    with pytest.raises(OSError, match="no aggregate cpu line"):
        host_capacity._proc_stat_ticks("intr 1\n")  # noqa: SLF001


def test_this_machine_reads_a_busy_fraction() -> None:
    """The real reader on whatever platform runs the suite: in range, no error."""
    assert 0.0 <= host_capacity.read_busy_fraction() <= 1.0


@pytest.mark.parametrize(
    "ceiling",
    [
        Ceiling(cpus=7.0, memory_mb=1, leases=1, source=DockerCeilingSource.CONFIG_OVERRIDE),
        Ceiling(cpus=0.0, memory_mb=0, leases=0, source=DockerCeilingSource.UNKNOWN),
    ],
)
def test_no_load_is_recorded_for_an_override_or_an_unknown_ceiling(ceiling) -> None:
    assert host_capacity.host_external_load(ceiling, held_cpus=0.0, read_load=_fails).cpus == 0.0


def test_switching_the_gate_off_records_no_load(monkeypatch) -> None:
    monkeypatch.setattr(settings, "host_load_aware", False)

    assert host_capacity.host_external_load(_PROBED, held_cpus=0.0, read_load=_load(9)).cpus == 0


# ---- recording --------------------------------------------------------------


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="probed")
def probed_fixture(monkeypatch) -> None:
    """The host ceiling comes from the probe (conftest overrides it), on a 10-core box."""
    monkeypatch.setattr(settings, "host_capacity_cpus", 0.0)
    monkeypatch.setattr(settings, "host_capacity_memory_mb", 0)
    monkeypatch.setattr(host_capacity.os, "cpu_count", lambda: 10)


def test_a_host_measurement_records_the_outside_load(session, probed) -> None:
    with mock.patch.object(host_capacity, "read_busy_fraction", return_value=0.95):
        docker_leases.refresh_ceiling(session, pool_name=CapacityPool.HOST)

    row = load_pool(session, CapacityPool.HOST)
    assert row.ceiling_source is DockerCeilingSource.PROBE
    assert row.external_cpus == 9.5
    assert row.probe_error == ""


def test_a_host_measurement_records_the_load_per_cpu(session, probed, monkeypatch) -> None:
    monkeypatch.setattr(host_capacity.os, "getloadavg", lambda: (163.0, 120.0, 90.0))
    with mock.patch.object(host_capacity, "read_busy_fraction", return_value=1.0):
        docker_leases.refresh_ceiling(session, pool_name=CapacityPool.HOST)

    assert load_pool(session, CapacityPool.HOST).host_load_per_cpu == 16.3


def test_an_unreadable_load_average_leaves_the_base_patience_and_says_why(
    session, probed, monkeypatch
) -> None:
    def broken() -> tuple[float, float, float]:
        raise OSError("getloadavg failed")

    monkeypatch.setattr(host_capacity.os, "getloadavg", broken)
    with mock.patch.object(host_capacity, "read_busy_fraction", return_value=0.95):
        docker_leases.refresh_ceiling(session, pool_name=CapacityPool.HOST)

    row = load_pool(session, CapacityPool.HOST)
    assert (row.external_cpus, row.host_load_per_cpu) == (9.5, 0.0)
    assert "load average: getloadavg failed" in row.probe_error


def test_a_failed_load_read_is_recorded_as_busy_and_says_why(session, probed) -> None:
    with mock.patch.object(host_capacity, "read_busy_fraction", side_effect=OSError(5, "nope")):
        docker_leases.refresh_ceiling(session, pool_name=CapacityPool.HOST)

    row = load_pool(session, CapacityPool.HOST)
    assert row.external_cpus == row.ceiling_cpus > 0
    assert "could not read cpu utilisation" in row.probe_error


def test_a_waiter_is_judged_by_a_fresh_load_reading(session, probed) -> None:
    with mock.patch.object(host_capacity, "read_busy_fraction", return_value=1.0):
        docker_leases.refresh_ceiling(session, pool_name=CapacityPool.HOST)
        holder = _reserve(session, label="suite", cpus=1.0)
        waiter = _reserve(session, label="second suite", cpus=2.0)
    assert holder.granted and not waiter.granted

    row = load_pool(session, CapacityPool.HOST)
    row.probed_at = utcnow() - timedelta(seconds=settings.host_load_max_age_seconds + 1)
    session.add(row)
    session.commit()
    with mock.patch.object(host_capacity, "read_busy_fraction", return_value=0.1):
        promoted = docker_leases.drain_waiters(session)

    assert promoted == [waiter.lease_id]


def test_an_idle_machine_with_a_high_load_average_holds_nothing_back(session, probed) -> None:
    """The 2026-12-02 shape: a 2-cpu claim beside a holder, load average 12.95
    on 10 cores, 62% idle. It once waited its whole patience; it fits now."""
    with (
        mock.patch.object(host_capacity.os, "getloadavg", return_value=(12.95, 12.0, 11.0)),
        mock.patch.object(host_capacity, "read_busy_fraction", return_value=0.38),
    ):
        docker_leases.refresh_ceiling(session, pool_name=CapacityPool.HOST)
        assert _reserve(session, label="suite", cpus=2.0).granted
        # Measured with the suite holding, as the drain re-measures every 15s.
        docker_leases.refresh_ceiling(session, pool_name=CapacityPool.HOST)
        waiter = _reserve(session, label="client-tests", cpus=2.0)

    assert load_pool(session, CapacityPool.HOST).external_cpus == 1.8
    assert waiter.granted


# ---- granting ---------------------------------------------------------------


def _host(session, *, cpus: float = 7.0, external: float = 0.0) -> None:
    """A host pool of `cpus` with `external` busy outside the ledger.

    Marked as an override so the drain does not re-measure this machine's real
    load over the figure the test set.
    """
    row = load_pool(session, CapacityPool.HOST)
    row.ceiling_cpus = cpus
    row.ceiling_memory_mb = 64 * 1024
    row.ceiling_leases = 8
    row.ceiling_source = DockerCeilingSource.CONFIG_OVERRIDE
    row.external_cpus = external
    session.add(row)
    session.commit()


def _set_external(session, external: float) -> None:
    session.expire_all()
    row = load_pool(session, CapacityPool.HOST)
    row.external_cpus = external
    session.add(row)
    session.commit()


def _reserve(session, *, label: str, cpus: float):
    return docker_leases.reserve(
        session,
        holder_label=label,
        footprint=DockerFootprint.CUSTOM,
        cpus=cpus,
        memory_mb=512,
        pool=CapacityPool.HOST,
    )


def test_an_empty_ledger_admits_its_head_whatever_the_load(session) -> None:
    _host(session, external=7.0)

    assert _reserve(session, label="suite", cpus=4.0).granted


def test_outside_load_holds_back_a_claim_beside_a_holder(session) -> None:
    _host(session, external=6.0)
    assert _reserve(session, label="stack", cpus=1.0).granted

    waiter = _reserve(session, label="suite", cpus=4.0)

    assert not waiter.granted
    lease = session.get(DockerLease, waiter.lease_id)
    (short,) = shortfalls(CapacityPool.HOST, load_pool(session, CapacityPool.HOST), lease)
    assert (short.resource, short.free, short.outside_load) == (CapacityResource.CPUS, 0.0, 6.0)


def test_the_board_explains_a_gap_between_available_and_free(session) -> None:
    """ "5 available" beside "0 free" once had nothing between them saying why."""
    _host(session, external=4.0)
    assert _reserve(session, label="stack", cpus=1.0).granted
    _reserve(session, label="suite", cpus=4.0)

    board = docker_board.capacity_status(session)

    assert board["host"]["available"]["cpus"] == 6.0
    assert board["host"]["available_after_load"] == {"cpus": 2.0}
    (gap,) = [gap for gap in board["head_shortfall"] if gap["pool"] == "host"]
    assert (gap["free"], gap["outside_load"]) == (2.0, 4.0)


def test_the_held_back_claim_is_granted_when_the_load_goes(session) -> None:
    _host(session, external=6.0)
    assert _reserve(session, label="stack", cpus=1.0).granted
    waiter = _reserve(session, label="suite", cpus=4.0)

    _set_external(session, 1.0)

    assert docker_leases.drain_waiters(session) == [waiter.lease_id]


def test_a_small_claim_is_never_held_back_by_load(session) -> None:
    _host(session, external=6.5)
    assert _reserve(session, label="stack", cpus=1.0).granted

    assert _reserve(session, label="agent run", cpus=0.25).granted


def test_load_holds_a_claim_back_only_for_its_patience(session) -> None:
    _host(session, external=6.0)
    assert _reserve(session, label="stack", cpus=1.0).granted
    waiter = _reserve(session, label="suite", cpus=4.0)
    lease = session.get(DockerLease, waiter.lease_id)
    lease.requested_at = utcnow() - timedelta(seconds=settings.host_load_patience_seconds + 1)
    session.add(lease)
    session.commit()

    assert docker_leases.drain_waiters(session) == [waiter.lease_id]
    session.expire_all()
    assert session.get(DockerLease, waiter.lease_id).status is DockerLeaseStatus.HELD


def _held_back_since(session, *, load_per_cpu: float, waited: float):
    """A 4-cpu claim beside a holder, under 6 busy outside cores at `load_per_cpu`,
    that has waited `waited` seconds."""
    _host(session, external=6.0)
    row = load_pool(session, CapacityPool.HOST)
    row.host_load_per_cpu = load_per_cpu
    session.add(row)
    session.commit()
    assert _reserve(session, label="stack", cpus=1.0).granted
    waiter = _reserve(session, label="suite", cpus=4.0)
    lease = session.get(DockerLease, waiter.lease_id)
    lease.requested_at = utcnow() - timedelta(seconds=waited)
    session.add(lease)
    session.commit()
    return waiter


def test_the_patience_grows_with_how_far_past_its_limit_the_host_is(session) -> None:
    """2026-12-07..14: a quarter of heavy claims waited out a flat ten minutes and
    were admitted at a host load of 4-7 per cpu. At 6 per cpu (three times the
    2.0 ceiling) the base patience is not enough to get through."""
    base = settings.host_load_patience_seconds
    waiter = _held_back_since(session, load_per_cpu=6.0, waited=base + 1)

    assert docker_leases.drain_waiters(session) == []
    session.expire_all()
    assert session.get(DockerLease, waiter.lease_id).status is DockerLeaseStatus.WAITING


def test_the_grown_patience_still_ends(session) -> None:
    base = settings.host_load_patience_seconds
    waiter = _held_back_since(session, load_per_cpu=6.0, waited=3 * base + 1)

    assert docker_leases.drain_waiters(session) == [waiter.lease_id]


def test_the_patience_is_capped_below_the_wrappers_stall_timeout(session) -> None:
    """At 40 per cpu the factor is capped, so a claim is never held past the
    capacity wrapper's one-hour stall timeout by load alone."""
    cap = settings.host_load_patience_max_factor
    assert cap * settings.host_load_patience_seconds < 3600
    waiter = _held_back_since(
        session, load_per_cpu=40.0, waited=cap * settings.host_load_patience_seconds + 1
    )

    assert docker_leases.drain_waiters(session) == [waiter.lease_id]


@pytest.mark.parametrize(
    ("load_per_cpu", "factor"),
    [(0.0, 1.0), (1.5, 1.0), (2.0, 1.0), (3.0, 1.5), (8.0, 4.0), (16.3, 5.0)],
)
def test_the_patience_factor_is_one_at_or_under_the_ceiling_and_capped_above(
    load_per_cpu, factor
) -> None:
    assert docker_ledger.patience_factor(load_per_cpu) == factor


def test_load_never_lets_the_pool_book_past_its_ceiling(session) -> None:
    _host(session, external=0.0)
    assert _reserve(session, label="suite", cpus=4.0).granted

    assert not _reserve(session, label="second suite", cpus=4.0).granted
