"""A red the host caused is recorded as capacity-killed, never as a test failure.

A suite SIGKILLed by the memory killer, or failing with every core twice
oversubscribed, exits non-zero exactly like a real failure. `run_holding`
samples the host as the command ends and classifies the lease from that and
from how the command died; a signal this process relayed (an operator's stop, a
run timeout) is never the host's.
"""

from __future__ import annotations

import signal
from unittest import mock

import pytest
from loregarden.models.domain import (
    CapacityPool,
    DockerCeilingSource,
    DockerLease,
    DockerLeaseEndReason,
)
from loregarden.services.capacity import capacity_run
from loregarden.services.capacity.capacity_run import CapacityRequest, classify_end, run_holding
from loregarden.services.capacity.docker_ledger import load_pool
from loregarden.services.capacity.host_pressure import (
    CPU_SATURATED_FRACTION,
    LOAD_CEILING_PER_CPU,
    MEMORY_FLOOR_PCT,
    HostReading,
    sample_host,
)
from loregarden.services.signal_relay import EXIT_TIMED_OUT
from sqlmodel import Session, select

CALM = HostReading(memory_available_pct=60.0, load_per_cpu=0.5, cpu_busy_fraction=0.4)
OUT_OF_MEMORY = HostReading(memory_available_pct=MEMORY_FLOOR_PCT, load_per_cpu=0.5)
OVERSUBSCRIBED = HostReading(
    memory_available_pct=60.0,
    load_per_cpu=LOAD_CEILING_PER_CPU,
    cpu_busy_fraction=CPU_SATURATED_FRACTION,
)
#: 2026-12-02: load 12.95 on 10 cores with the machine 62% idle — threads
#: waiting on the disk, not a machine out of cpu.
IO_BOUND = HostReading(memory_available_pct=60.0, load_per_cpu=2.5, cpu_busy_fraction=0.38)
#: A high load average nobody could confirm with a utilisation reading.
LOAD_ONLY = HostReading(
    memory_available_pct=60.0, load_per_cpu=2.5, cpu_busy_fraction=None, error="cpu busy: x"
)
UNREAD = HostReading(memory_available_pct=None, load_per_cpu=None, error="memory: no sysctl")

KILLED = DockerLeaseEndReason.CAPACITY_KILLED
RELEASED = DockerLeaseEndReason.RELEASED


@pytest.mark.parametrize(
    ("code", "forwarded", "reading", "reason"),
    [
        (128 + signal.SIGKILL, None, CALM, KILLED),  # the memory killer
        (128 + signal.SIGTERM, None, CALM, KILLED),  # a supervisor reclaiming room
        (128 + signal.SIGTERM, signal.SIGTERM, CALM, RELEASED),  # relayed: someone stopped it
        (128 + signal.SIGKILL, signal.SIGTERM, CALM, RELEASED),
        (128 + signal.SIGINT, None, CALM, RELEASED),  # Ctrl-C is a person
        (1, None, OUT_OF_MEMORY, KILLED),
        (1, None, OVERSUBSCRIBED, KILLED),
        (1, None, CALM, RELEASED),  # a real failure
        (1, None, IO_BOUND, RELEASED),  # a high load average over idle cores
        (1, None, LOAD_ONLY, RELEASED),  # saturation nobody measured excuses nothing
        (1, None, UNREAD, RELEASED),  # nothing classified from a reading nobody took
        (0, None, OUT_OF_MEMORY, RELEASED),  # a pass is a pass
        (EXIT_TIMED_OUT, signal.SIGTERM, OUT_OF_MEMORY, RELEASED),  # its own timeout
        (127, None, OUT_OF_MEMORY, DockerLeaseEndReason.COMMAND_NOT_RUN),
        (None, None, CALM, DockerLeaseEndReason.COMMAND_NOT_RUN),
    ],
)
def test_how_a_held_command_ended_is_classified(code, forwarded, reading, reason) -> None:
    ending = classify_end(code, forwarded=forwarded, reading=reading)
    assert ending.reason is reason
    assert bool(ending.why) is (reason is KILLED)


def test_a_reading_that_fails_is_none_and_says_why() -> None:
    def broken() -> float:
        raise OSError("sysctl: unknown oid")

    reading = sample_host(read_memory=broken, read_load=lambda: 0.4, read_busy=lambda: 0.3)
    assert reading.memory_available_pct is None and reading.load_per_cpu == 0.4
    assert reading.cpu_busy_fraction == 0.3
    assert "sysctl: unknown oid" in reading.error
    assert not reading.at_limit


def test_a_failed_utilisation_read_is_none_and_says_why() -> None:
    def broken() -> float:
        raise OSError("host_statistics returned 5")

    reading = sample_host(read_memory=lambda: 50.0, read_load=lambda: 3.0, read_busy=broken)
    assert reading.cpu_busy_fraction is None
    assert "cpu busy: host_statistics returned 5" in reading.error
    assert not reading.at_limit


def test_a_reading_for_a_pass_does_not_wait_on_utilisation() -> None:
    def must_not_run() -> float:
        raise AssertionError("utilisation was read for a pass")

    reading = sample_host(
        read_memory=lambda: 50.0, read_load=lambda: 0.5, read_busy=must_not_run, measure_cpu=False
    )
    assert (reading.cpu_busy_fraction, reading.error) == (None, "")


@pytest.fixture(name="host")
def host_fixture(isolated_db):
    with Session(isolated_db) as session:
        row = load_pool(session, CapacityPool.HOST)
        row.ceiling_cpus = 4.0
        row.ceiling_memory_mb = 8192
        row.ceiling_leases = 4
        row.ceiling_source = DockerCeilingSource.CONFIG_OVERRIDE
        session.add(row)
        session.commit()


def _run(isolated_db, command: list[str], reading: HostReading, **kwargs) -> tuple[int, list[str]]:
    lines: list[str] = []
    with mock.patch.object(capacity_run, "sample_host", return_value=reading):
        code = run_holding(
            lambda: Session(isolated_db),
            CapacityRequest(label="pytest", cpus=1.0, memory_mb=512, stall_seconds=60.0),
            command,
            report=lines.append,
            **kwargs,
        )
    return code, lines


def _lease(isolated_db) -> DockerLease:
    with Session(isolated_db) as session:
        (lease,) = session.exec(select(DockerLease))
        return lease


def test_a_command_the_host_kills_ends_its_lease_capacity_killed_with_the_reading(
    isolated_db, host
) -> None:
    del host
    code, lines = _run(isolated_db, ["sh", "-c", "kill -KILL $$"], CALM)

    assert code == 128 + signal.SIGKILL
    lease = _lease(isolated_db)
    assert lease.end_reason is KILLED
    assert (lease.exit_code, lease.host_memory_available_pct, lease.host_load_per_cpu) == (
        137,
        60.0,
        0.5,
    )
    [said] = [line for line in lines if "CAPACITY-KILLED" in line]
    assert "SIGKILL" in said and lease.id in said and "not evidence about the code" in said


def test_a_failure_while_the_host_is_out_of_memory_is_capacity_killed(isolated_db, host) -> None:
    del host
    code, lines = _run(isolated_db, ["sh", "-c", "exit 1"], OUT_OF_MEMORY)

    assert code == 1  # the push still fails: the status is passed through
    assert _lease(isolated_db).end_reason is KILLED
    assert any("memory free 10%" in line for line in lines)


def test_a_failure_on_a_calm_host_is_an_ordinary_red(isolated_db, host) -> None:
    del host
    code, lines = _run(isolated_db, ["sh", "-c", "exit 1"], CALM)

    assert code == 1
    lease = _lease(isolated_db)
    assert (lease.end_reason, lease.exit_code) == (RELEASED, 1)
    assert not any("CAPACITY-KILLED" in line for line in lines)


def test_the_run_timeout_counts_from_the_grant_and_is_not_the_hosts_kill(isolated_db, host) -> None:
    del host
    # A zero timeout has passed the moment the command starts, and `sleep 30` cannot
    # have ended by then: the stop is certain without the test waiting for it.
    code, lines = _run(isolated_db, ["sleep", "30"], OUT_OF_MEMORY, run_timeout=0)

    assert code == EXIT_TIMED_OUT
    assert _lease(isolated_db).end_reason is RELEASED
    assert any("outlived its run timeout" in line for line in lines)
