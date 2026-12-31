"""`loregarden capacity run`: hold capacity for exactly as long as a command runs.

The properties a pre-push hook depends on:

- the command's exit status is the caller's, and the lease is released after it
  whatever that status was — including when the process is told to stop;
- a full machine means waiting in line for as long as the line keeps moving, and
  a line that stops moving gives the place back rather than leaving a waiter
  wedged at the head of the queue — saying it was still queued, not that the
  ledger failed;
- capacity that cannot be had raises *before* the command starts, so a wrapper
  can tell "the ledger failed" from "the tests failed";
- two of these at once on a machine with room for one run one after the other.
"""

from __future__ import annotations

import argparse
import itertools
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from loregarden.cli import capacity as capacity_cli
from loregarden.cli.errors import UsageError
from loregarden.config import settings
from loregarden.models.domain import (
    CapacityPool,
    DockerCeilingSource,
    DockerFootprint,
    DockerGrantState,
    DockerLease,
    DockerLeaseEndReason,
    DockerLeaseStatus,
)
from loregarden.services.capacity import capacity_run, docker_leases, host_capacity
from loregarden.services.capacity.capacity_run import (
    CALLER_REPO_ROOT_ENV,
    REPO_ROOT_ENV,
    WORKERS_ENV,
    CapacityNotGranted,
    CapacityQueueStalled,
    CapacityRequest,
    acquire,
    child_environment,
    run_holding,
)
from loregarden.services.capacity.docker_ledger import load_pool
from loregarden.services.capacity.host_pressure import HostReading
from loregarden.services.push_footprint import FootprintSpec, set_push_footprint
from loregarden.testing.factories import make_workspace
from loregarden.testing.lefthook_config import hook_jobs
from sqlalchemy import create_engine
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.slow_test_ceiling import load_factor

SERVER_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def calm_host():
    """A host with room, so a red here is RELEASED on any machine running the suite.

    `run_holding` samples the real host as a command ends, and a CI runner past
    two loads per cpu would otherwise turn every `exit 7` in this module into a
    CAPACITY_KILLED end. `test_capacity_killed.py` covers the other readings.
    """
    with mock.patch.object(
        capacity_run,
        "sample_host",
        return_value=HostReading(memory_available_pct=60.0, load_per_cpu=0.5),
    ):
        yield


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="host")
def host_fixture(session):
    """A 4-cpu / 8 GB host, written to the pool row."""
    row = load_pool(session, CapacityPool.HOST)
    row.ceiling_cpus = 4.0
    row.ceiling_memory_mb = 8192
    row.ceiling_leases = 4
    row.ceiling_source = DockerCeilingSource.CONFIG_OVERRIDE
    session.add(row)
    session.commit()
    return row


def _request(**overrides) -> CapacityRequest:
    fields = {"label": "pytest", "cpus": 2.0, "memory_mb": 2048, "stall_seconds": 60.0}
    fields.update(overrides)
    return CapacityRequest(**fields)


def _leases(session) -> list[DockerLease]:
    session.expire_all()
    return list(session.exec(select(DockerLease)))


def test_the_command_runs_under_a_lease_and_its_status_is_passed_through(
    isolated_db, session, host, tmp_path
) -> None:
    seen = tmp_path / "workers"
    started = tmp_path / "started"

    code = run_holding(
        lambda: Session(isolated_db),
        _request(),
        ["sh", "-c", f'printf %s "${WORKERS_ENV}" > {seen}; exit 7'],
        report=lambda _line: None,
        started_file=started,
    )

    assert code == 7
    assert started.exists()
    assert seen.read_text() == "2"
    (lease,) = _leases(session)
    assert lease.status is DockerLeaseStatus.RELEASED
    assert lease.end_reason is DockerLeaseEndReason.RELEASED
    assert lease.pool is CapacityPool.HOST
    assert (load_pool(session, CapacityPool.HOST).held_cpus, lease.holder_pid) == (0, os.getpid())


def test_the_command_runs_where_the_caller_stood(isolated_db, host, tmp_path) -> None:
    """A hook's `bash .lefthook/scripts/x.sh` is relative to the repo, not the server dir."""
    caller = tmp_path / "repo"
    (caller / "scripts").mkdir(parents=True)
    (caller / "scripts" / "check.sh").write_text("exit 5\n")

    code = run_holding(
        lambda: Session(isolated_db),
        _request(),
        ["sh", "scripts/check.sh"],
        report=lambda _line: None,
        cwd=caller,
    )

    assert code == 5


def test_the_cli_runs_the_command_in_the_callers_directory(tmp_path) -> None:
    """`scripts/loregarden-cli.sh` cds into server/ for uv; the held command must not follow it."""
    caller = tmp_path / "repo"
    caller.mkdir()
    args = argparse.Namespace(
        held_command=["--", "true"],
        footprint="light",
        cpus=0.0,
        memory_mb=0,
        label="pytest",
        pool=CapacityPool.HOST.value,
        stall_timeout=1.0,
        ttl=None,
        expect=None,
        workspace=None,
        parent_lease="",
        priority=None,
        started_file="started",
        capacity_class="ordinary",
        repo=None,
        push_command=None,
        run_timeout=None,
    )

    with (
        mock.patch.dict(os.environ, {capacity_cli.CALLER_CWD_ENV: str(caller)}),
        mock.patch.object(capacity_cli.db_session, "init_db"),
        mock.patch.object(capacity_cli, "run_holding", return_value=0) as held,
        pytest.raises(SystemExit),
    ):
        capacity_cli._run(args)

    assert held.call_args.kwargs["cwd"] == caller
    assert held.call_args.kwargs["started_file"] == caller / "started"


def _parse_capacity_run(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    capacity_cli.register(parser.add_subparsers())
    return parser.parse_args(["run", *argv])


def test_the_cli_passes_a_priority_reason_to_the_request(tmp_path) -> None:
    args = _parse_capacity_run(
        ["--label", "fix", "--footprint", "heavy", "--priority", "unblocks the queue", "--", "true"]
    )

    with (
        mock.patch.dict(os.environ, {capacity_cli.CALLER_CWD_ENV: str(tmp_path)}),
        mock.patch.object(capacity_cli.db_session, "init_db"),
        mock.patch.object(capacity_cli, "run_holding", return_value=0) as held,
        pytest.raises(SystemExit),
    ):
        capacity_cli._run(args)

    assert held.call_args.args[1].priority_reason == "unblocks the queue"


def test_the_cli_refuses_a_blank_priority_reason(tmp_path) -> None:
    args = _parse_capacity_run(
        ["--label", "fix", "--footprint", "heavy", "--priority", "  ", "--", "true"]
    )

    with mock.patch.object(capacity_cli, "run_holding") as held, pytest.raises(UsageError):
        capacity_cli._run(args)
    held.assert_not_called()


def test_the_cli_refuses_a_caller_directory_that_is_gone(tmp_path) -> None:
    with mock.patch.dict(os.environ, {capacity_cli.CALLER_CWD_ENV: str(tmp_path / "gone")}):
        with pytest.raises(UsageError):
            capacity_cli._caller_cwd()


def test_a_full_machine_means_waiting_then_running(session, host) -> None:
    holder = docker_leases.reserve(
        session,
        holder_label="other push",
        footprint=DockerFootprint.CUSTOM,
        cpus=4.0,
        memory_mb=4096,
        pool=CapacityPool.HOST,
    )
    lines: list[str] = []

    def sleep(_seconds: float) -> None:
        # The other push finishes while this one waits.
        docker_leases.release_lease(session, holder.lease_id)

    reservation = acquire(session, _request(), report=lines.append, sleep=sleep)

    assert reservation.granted
    assert any("waiting for host capacity" in line for line in lines)
    lease = session.get(DockerLease, reservation.lease_id)
    assert lease.status is DockerLeaseStatus.HELD
    assert lease.last_polled_at is not None  # what keeps it out of the abandonment sweep


def test_a_line_that_stops_moving_gives_its_place_back(session, host) -> None:
    docker_leases.reserve(
        session,
        holder_label="other push",
        footprint=DockerFootprint.CUSTOM,
        cpus=4.0,
        memory_mb=4096,
        pool=CapacityPool.HOST,
    )
    ticks = iter(range(0, 1000, 30))

    with pytest.raises(CapacityQueueStalled, match="still queued"):
        acquire(
            session,
            _request(stall_seconds=60),
            report=lambda _line: None,
            sleep=lambda _seconds: None,
            clock=lambda: float(next(ticks)),
        )

    waiter = next(lease for lease in _leases(session) if lease.holder_label.startswith("pytest"))
    assert waiter.status is DockerLeaseStatus.RELEASED
    assert waiter.end_reason is DockerLeaseEndReason.ABANDONED


#: The ledger on 2026-10-03, when a push gave up at "1 ahead" after 3604s: a
#: 10-core / 64 GB host booking 7 cpus / 48332 MB, one heavy pre-push suite and
#: one service lease held, six more heavy suites queued behind them.
_HEAVY_CPUS, _HEAVY_MB = 4.0, 8192
#: The longest clean hold the ledger had recorded for a pre-push server suite.
_SLOWEST_SUITE_SECONDS = 2765


@pytest.fixture(name="busy_host")
def busy_host_fixture(session, monkeypatch) -> list[str]:
    """The 2026-10-03 load, one heavy at a time. Its suites' lease ids, oldest first."""
    # Room for one heavy and the gateway, as 7 cpus were when `heavy` was 4.
    # Pinned in settings too: the waiter's own reap pass re-derives the ceiling.
    monkeypatch.setattr(settings, "host_capacity_cpus", 5.0)
    monkeypatch.setattr(settings, "host_capacity_memory_mb", 48332)
    monkeypatch.setattr(settings, "host_capacity_max_leases", 16)
    row = load_pool(session, CapacityPool.HOST)
    row.ceiling_cpus = 5.0
    row.ceiling_memory_mb = 48332
    row.ceiling_leases = 16
    row.ceiling_source = DockerCeilingSource.CONFIG_OVERRIDE
    session.add(row)
    session.commit()
    # History, so the queue has an estimate to report: suites that ran and left.
    finished = datetime.now(timezone.utc) - timedelta(hours=1)
    for index in range(3):
        session.add(
            DockerLease(
                status=DockerLeaseStatus.RELEASED,
                end_reason=DockerLeaseEndReason.RELEASED,
                holder_label=f"earlier suite {index}",
                pool=CapacityPool.HOST,
                footprint=DockerFootprint.HEAVY,
                cpus=_HEAVY_CPUS,
                memory_mb=_HEAVY_MB,
                position=0,
                granted_at=finished - timedelta(seconds=1800),
                released_at=finished,
            )
        )
    session.commit()
    suites = []
    for index in range(7):
        claim = docker_leases.reserve(
            session,
            holder_label=f"pre-push server-tests · suite {index}",
            footprint=DockerFootprint.HEAVY,
            pool=CapacityPool.HOST,
        )
        suites.append(claim.lease_id)
        if index == 0:
            docker_leases.reserve(
                session,
                holder_label="gateway",
                footprint=DockerFootprint.SERVICE,
                pool=CapacityPool.HOST,
            )
    statuses = [session.get(DockerLease, lease_id).status for lease_id in suites]
    assert statuses == [DockerLeaseStatus.HELD] + [DockerLeaseStatus.WAITING] * 6
    return suites


class _QueueClock:
    """A fake monotonic clock; each heavy suite ahead finishes `every` seconds after the last."""

    def __init__(self, session, suites: list[str], *, every: float | None) -> None:
        self.now = 0.0
        self._session = session
        self._suites = list(suites)
        self._every = every
        self._next = every

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        while self._next is not None and self.now >= self._next and self._suites:
            # The oldest suite finishes; releasing it drains the next into its place.
            docker_leases.release_lease(self._session, self._suites.pop(0))
            self._next += self._every


def test_a_push_behind_six_heavy_suites_waits_its_turn_and_runs(session, busy_host) -> None:
    """The 2026-10-03 failure: seven suites ahead, each up to the slowest ever seen."""
    clock = _QueueClock(session, busy_host, every=_SLOWEST_SUITE_SECONDS)
    lines: list[str] = []

    reservation = acquire(
        session,
        _request(footprint=DockerFootprint.HEAVY, cpus=0.0, memory_mb=0, stall_seconds=3600),
        report=lines.append,
        sleep=clock.sleep,
        clock=clock,
    )

    assert reservation.granted
    # It ran after all seven suites ahead finished — five times the old one-hour cap.
    assert clock.now >= 7 * _SLOWEST_SUITE_SECONDS
    assert any("6 ahead, about" in line for line in lines)
    assert any("0 ahead" in line for line in lines)


def test_a_line_whose_holder_hangs_gives_up_saying_it_was_still_queued(session, busy_host) -> None:
    clock = _QueueClock(session, busy_host, every=None)

    with pytest.raises(CapacityQueueStalled) as stalled:
        acquire(
            session,
            _request(footprint=DockerFootprint.HEAVY, cpus=0.0, memory_mb=0, stall_seconds=3600),
            report=lambda _line: None,
            sleep=clock.sleep,
            clock=clock,
        )

    assert 3600 <= clock.now < 3600 + 60
    message = str(stalled.value)
    assert "6 ahead" in message
    assert "about " in message  # the estimate, from the suites' history
    assert "pre-push server-tests · suite 0" in message  # who is holding the line
    mine = next(lease for lease in _leases(session) if lease.holder_label.startswith("pytest"))
    assert mine.end_reason is DockerLeaseEndReason.ABANDONED


def test_the_stall_clock_restarts_whenever_something_ahead_finishes(session, busy_host) -> None:
    """One release at 3000s buys a fresh 3600s, not the 600s left on the first."""
    clock = _QueueClock(session, busy_host[:1], every=3000)

    with pytest.raises(CapacityQueueStalled):
        acquire(
            session,
            _request(footprint=DockerFootprint.HEAVY, cpus=0.0, memory_mb=0, stall_seconds=3600),
            report=lambda _line: None,
            sleep=clock.sleep,
            clock=clock,
        )

    assert 3000 + 3600 <= clock.now < 3000 + 3600 + 60


def _prepush_footprint(command: str) -> DockerFootprint:
    """The `--footprint` lefthook.yml books for one pre-push command."""
    words = hook_jobs(OWN_CHECKOUT_ROOT / "lefthook.yml", "pre-push")[command]["run"].split()
    return DockerFootprint(words[words.index("--footprint") + 1])


def test_prepush_footprints_share_the_host(session, monkeypatch) -> None:
    """A client run is granted beside another push's server suite, not queued behind it.

    The pool is this machine's: 7 cpus / 48332 MB booked on a 10-core, 64 GB host.
    """
    monkeypatch.setattr(settings, "host_capacity_cpus", 7.0)
    monkeypatch.setattr(settings, "host_capacity_memory_mb", 48332)
    monkeypatch.setattr(settings, "host_capacity_max_leases", 16)
    server = docker_leases.reserve(
        session,
        holder_label="pre-push server-tests",
        footprint=_prepush_footprint("server-tests"),
        pool=CapacityPool.HOST,
    )
    assert server.granted

    client = docker_leases.reserve(
        session,
        holder_label="pre-push client-tests",
        footprint=_prepush_footprint("client-tests"),
        pool=CapacityPool.HOST,
    )

    assert client.granted


def test_two_heavy_suites_share_the_host_with_the_agents(session, monkeypatch) -> None:
    """On this machine's pool, beside a cpu of standing agent leases. A third waits."""
    monkeypatch.setattr(settings, "host_capacity_cpus", 7.0)
    monkeypatch.setattr(settings, "host_capacity_memory_mb", 48332)
    monkeypatch.setattr(settings, "host_capacity_max_leases", 6)
    agents = docker_leases.reserve(
        session,
        holder_label="two orchestrations",
        footprint=DockerFootprint.CUSTOM,
        cpus=1.0,
        memory_mb=1024,
        pool=CapacityPool.HOST,
    )
    assert agents.granted

    granted = [
        docker_leases.reserve(
            session,
            holder_label=f"suite {number}",
            footprint=DockerFootprint.HEAVY,
            pool=CapacityPool.HOST,
        ).granted
        for number in range(3)
    ]

    assert granted == [True, True, False]


def test_the_cli_exits_75_when_the_line_stopped_moving(tmp_path) -> None:
    """capacity-run.sh tells "still queued" from "the ledger failed" by this code."""
    args = argparse.Namespace(
        held_command=["--", "true"],
        footprint="heavy",
        cpus=0.0,
        memory_mb=0,
        label="pytest",
        pool=CapacityPool.HOST.value,
        stall_timeout=1.0,
        ttl=None,
        expect=None,
        workspace=None,
        parent_lease="",
        priority=None,
        started_file=None,
        capacity_class="ordinary",
        repo=None,
        push_command=None,
        run_timeout=None,
    )
    stalled = CapacityQueueStalled("still queued — 3 ahead")

    with (
        mock.patch.dict(os.environ, {capacity_cli.CALLER_CWD_ENV: str(tmp_path)}),
        mock.patch.object(capacity_cli.db_session, "init_db"),
        mock.patch.object(capacity_cli, "run_holding", side_effect=stalled),
        pytest.raises(SystemExit) as exited,
    ):
        capacity_cli._run(args)

    assert exited.value.code == capacity_cli.EXIT_QUEUE_STALLED == 75


@pytest.mark.parametrize("command", [["sh", "-c", "exit 127"], ["sh", "-c", "exit 126"]])
def test_a_command_the_shell_could_not_run_is_not_recorded_as_a_hold(
    isolated_db, session, host, tmp_path, command
) -> None:
    """Every capacity-gated push once died at once with "No such file", and
    those instant clean releases dragged the wait estimate down to seconds."""
    code = run_holding(
        lambda: Session(isolated_db), _request(), command, report=lambda _line: None, cwd=tmp_path
    )

    assert code in (126, 127)
    (lease,) = _leases(session)
    assert lease.end_reason is DockerLeaseEndReason.COMMAND_NOT_RUN


def test_a_command_that_cannot_be_started_is_not_recorded_as_a_hold(
    isolated_db, session, host, tmp_path
) -> None:
    with pytest.raises(FileNotFoundError):
        run_holding(
            lambda: Session(isolated_db),
            _request(),
            [str(tmp_path / "missing")],
            report=lambda _line: None,
            cwd=tmp_path,
        )

    (lease,) = _leases(session)
    assert lease.status is DockerLeaseStatus.RELEASED
    assert lease.end_reason is DockerLeaseEndReason.COMMAND_NOT_RUN


def test_an_unmeasurable_host_refuses_before_the_command_starts(
    isolated_db, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(settings, "host_capacity_cpus", 0.0)
    started = tmp_path / "started"
    ran = tmp_path / "ran"
    failed_probe = host_capacity.HostProbe(error="sysctl hw.memsize exited 1")

    with (
        mock.patch.object(host_capacity, "probe_host", return_value=failed_probe),
        pytest.raises(CapacityNotGranted, match="host_unavailable"),
    ):
        run_holding(
            lambda: Session(isolated_db),
            _request(),
            ["touch", str(ran)],
            report=lambda _line: None,
            started_file=started,
        )

    assert not started.exists()
    assert not ran.exists()


def test_a_footprint_bigger_than_the_machine_claims_the_whole_pool(session, host) -> None:
    lines: list[str] = []

    reservation = acquire(
        session,
        _request(footprint=DockerFootprint.HEAVY, cpus=0.0, memory_mb=0),
        report=lines.append,
    )

    # heavy is 3 cpus / 8192 MB; this host books 4 cpus / 8192 MB in all.
    assert reservation.granted
    assert (reservation.cpus, reservation.memory_mb) == (3.0, 8192)

    row = load_pool(session, CapacityPool.HOST)
    row.ceiling_cpus = 2.0
    session.add(row)
    session.commit()
    docker_leases.release_lease(session, reservation.lease_id)

    smaller = acquire(
        session,
        _request(label="again", footprint=DockerFootprint.HEAVY, cpus=0.0, memory_mb=0),
        report=lines.append,
    )
    assert smaller.granted
    assert smaller.cpus == 2.0
    assert any("more than this machine's whole host pool" in line for line in lines)


def _exit_line(isolated_db, command: list[str]) -> str:
    lines: list[str] = []
    run_holding(lambda: Session(isolated_db), _request(), command, report=lines.append)
    return lines[-1]


def _ran_two_seconds(monkeypatch) -> None:
    """`capacity_run`'s clock, stepping a second per reading.

    The run is read four times before its use is judged, so it reads as having
    run two seconds, past the one-second floor below which nothing is said. A
    command that sleeps past that floor instead spent real seconds per test.
    """
    monkeypatch.setattr(
        capacity_run, "time", SimpleNamespace(monotonic=itertools.count(0.0, 1.0).__next__)
    )


def test_a_run_says_how_little_of_its_grant_it_used(isolated_db, host, monkeypatch) -> None:
    _ran_two_seconds(monkeypatch)
    line = _exit_line(isolated_db, ["true"])
    assert line.endswith(", on 0.0 of 2 cpus (ask for fewer next time: --cpus)")


def test_a_run_that_used_its_grant_is_not_told_to_ask_for_less(
    isolated_db, host, monkeypatch
) -> None:
    spin = "import time\nend = time.time() + 1.5\nwhile time.time() < end: pass"
    line = _exit_line(isolated_db, [sys.executable, "-c", spin])
    assert " of 2 cpus" in line
    _ran_two_seconds(monkeypatch)
    with mock.patch.object(capacity_run, "_child_cpu_seconds", side_effect=[0.0, 1e6]):
        assert "ask for fewer" not in _exit_line(isolated_db, ["true"])


def test_what_an_earlier_child_used_is_not_this_runs(isolated_db, host, monkeypatch) -> None:
    _ran_two_seconds(monkeypatch)
    with mock.patch.object(capacity_run, "_child_cpu_seconds", side_effect=[1e6, 1e6]):
        assert "on 0.0 of 2 cpus" in _exit_line(isolated_db, ["true"])


def test_a_run_too_short_to_measure_says_nothing() -> None:
    # Asked of the rule itself, with the run's start taken just now. Through
    # `run_holding` with `true`, the spawn and the lease bookkeeping alone passed
    # the one-second floor at a load average near 140, and the test failed on a
    # wall clock rather than on the rule.
    assert capacity_run._use_of_grant(0.0, time.monotonic(), 2) == ""


def test_the_lease_is_renewed_while_the_command_runs(isolated_db, session, host) -> None:
    run_holding(
        lambda: Session(isolated_db),
        _request(),
        [sys.executable, "-c", "import time; time.sleep(1.0)"],
        report=lambda _line: None,
        heartbeat_seconds=0.2,
    )

    (lease,) = _leases(session)
    assert lease.last_renewed_at is not None and lease.granted_at is not None
    assert lease.last_renewed_at > lease.granted_at


# ---- the real CLI, as a hook runs it ------------------------------------


def _cli_env(database: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("LOREGARDEN_")}
    env.update(
        {
            # Pinned, not inherited: with the repo root at the primary checkout,
            # config applies data/memory.local.json over LOREGARDEN_DATABASE_URL
            # and the CLI writes to the LIVE ledger. scripts/loregarden-cli.sh
            # keeps a root that is already set.
            "LOREGARDEN_REPO_ROOT": str(database.parent),
            "LOREGARDEN_DATABASE_URL": f"sqlite:///{database}",
            "LOREGARDEN_HOST_CAPACITY_CPUS": "2",
            "LOREGARDEN_HOST_CAPACITY_MEMORY_MB": "4096",
            "LOREGARDEN_DOCKER_POLL_MIN_INTERVAL_SECONDS": "1",
            # A waiter otherwise sleeps a fraction of its TTL-bound estimate —
            # tens of seconds — before noticing the lease ahead was released.
            "LOREGARDEN_DOCKER_POLL_MAX_INTERVAL_SECONDS": "1",
        }
    )
    return env


def _cli(*args: str) -> list[str]:
    return [sys.executable, "-m", "loregarden.cli.main", "capacity", "run", *args]


def _wait_for_status(database: Path, status: DockerLeaseStatus, *, timeout: float = 60.0) -> None:
    """Poll the ledger until a lease reaches `status`, within `timeout` x load factor.

    Each wait covers a `capacity run` CLI booting its interpreter and imports, and
    a flat minute was not enough at a load factor of 21 (lg-carry-product-817's
    publish cut): the second CLI had not asked for its lease when the wait gave up.
    """
    timeout *= load_factor()
    engine = create_engine(f"sqlite:///{database}")
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if database.exists():
                with Session(engine) as session:
                    try:
                        statuses = [lease.status for lease in session.exec(select(DockerLease))]
                    except Exception:  # noqa: BLE001 — table not created yet; poll again
                        statuses = []
                if status in statuses:
                    return
            time.sleep(0.2)
    finally:
        engine.dispose()
    raise AssertionError(f"no lease reached {status} within {timeout}s")


def test_two_runs_with_room_for_one_do_not_overlap(tmp_path) -> None:
    database = tmp_path / "ledger.db"
    env = _cli_env(database)
    # The first command holds its lease until the second is seen queued behind
    # it, so the second really did ask while the first held. A fixed sleep
    # could end before the second CLI finished starting, and then the order
    # asserted below would hold without anything having been queued.
    release = tmp_path / "release"
    stamp = (
        "import os, sys, time; open(sys.argv[1], 'w').write(str(time.time())); "
        f"deadline = time.monotonic() + {120 * load_factor()}\n"
        "while not os.path.exists(sys.argv[3]) and time.monotonic() < deadline: time.sleep(0.05)\n"
        "open(sys.argv[2], 'w').write(str(time.time()))"
    )

    def run(name: str) -> subprocess.Popen:
        return subprocess.Popen(
            _cli(
                "--label",
                name,
                "--cpus",
                "2",
                "--memory-mb",
                "1024",
                "--",
                sys.executable,
                "-c",
                stamp,
                str(tmp_path / f"{name}.start"),
                str(tmp_path / f"{name}.end"),
                str(release),
            ),
            cwd=SERVER_ROOT,
            env=env,
        )

    first = run("first")
    _wait_for_status(database, DockerLeaseStatus.HELD)
    second = run("second")
    _wait_for_status(database, DockerLeaseStatus.WAITING)
    release.touch()
    assert first.wait(timeout=120 * load_factor()) == 0
    assert second.wait(timeout=120 * load_factor()) == 0

    first_end = float((tmp_path / "first.end").read_text())
    second_start = float((tmp_path / "second.start").read_text())
    assert second_start >= first_end


def test_sigterm_stops_the_command_and_releases_the_lease(tmp_path) -> None:
    database = tmp_path / "ledger.db"
    started = tmp_path / "started"
    process = subprocess.Popen(
        _cli(
            "--label",
            "stopped",
            "--cpus",
            "1",
            "--memory-mb",
            "512",
            "--started-file",
            str(started),
            "--",
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
        ),
        cwd=SERVER_ROOT,
        env=_cli_env(database),
    )
    _wait_for_status(database, DockerLeaseStatus.HELD)
    deadline = time.monotonic() + 30
    while not started.exists() and time.monotonic() < deadline:
        time.sleep(0.1)

    process.send_signal(signal.SIGTERM)

    assert process.wait(timeout=60) == 128 + signal.SIGTERM
    engine = create_engine(f"sqlite:///{database}")
    try:
        with Session(engine) as session:
            (lease,) = session.exec(select(DockerLease)).all()
            assert lease.status is DockerLeaseStatus.RELEASED
    finally:
        engine.dispose()


# `uv run`, interpreter start-up and every migration on a fresh database:
# allow for a loaded 4-worker pre-push. The subprocess timeout below is the bound.
@pytest.mark.timeout(360)
def test_the_real_cli_script_runs_the_command_where_it_was_called(tmp_path) -> None:
    """scripts/loregarden-cli.sh cds into server/ to start Python. The held
    command must still run in the caller's directory: a pre-push hook passes
    `bash .lefthook/scripts/server-tests.sh`, relative to the repo, and every
    loregarden push failed with "No such file or directory" once the primary
    checkout gained `capacity run`."""
    caller = tmp_path / "caller"
    caller.mkdir()
    script = OWN_CHECKOUT_ROOT / "scripts" / "loregarden-cli.sh"

    result = subprocess.run(
        [
            "bash",
            str(script),
            "capacity",
            "run",
            "--label",
            "cwd",
            "--cpus",
            "1",
            "--memory-mb",
            "256",
            "--",
            "sh",
            "-c",
            'pwd -P > where; printf %s "${LOREGARDEN_CALLER_CWD-unset}" > inherited',
        ],
        cwd=caller,
        env=_cli_env(tmp_path / "ledger.db"),
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert result.returncode == 0, result.stderr
    assert (caller / "where").read_text().strip() == str(caller.resolve())
    # The command does not inherit the caller's directory: a nested `loregarden`
    # started another way, from elsewhere, would run its command here instead.
    assert (caller / "inherited").read_text() == "unset"
    # And it booked against this test's ledger, not the live one.
    engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
    try:
        with Session(engine) as session:
            labels = [lease.holder_label for lease in session.exec(select(DockerLease))]
    finally:
        engine.dispose()
    assert [label.split(" · ")[0] for label in labels] == ["cwd"]


# ---- the held command's repo root ------------------------------------------
#
# scripts/loregarden-cli.sh defaults LOREGARDEN_REPO_ROOT to the primary checkout
# so the CLI books against the one live ledger. The held command must not inherit
# that: tests run from a worktree read `agent_context/` through it, and once read
# the primary's seeds, failing 11 tests on a branch that was correct.

_GRANTED = docker_leases.DockerReservation(
    state=DockerGrantState.GRANTED, lease_id="lease-1", cpus=2.0
)


def test_the_held_command_gets_the_callers_own_repo_root_back():
    base = {REPO_ROOT_ENV: "/primary", CALLER_REPO_ROOT_ENV: "/worktree"}
    env = child_environment(_GRANTED, base)
    assert env[REPO_ROOT_ENV] == "/worktree"
    assert CALLER_REPO_ROOT_ENV not in env


def test_a_caller_with_no_repo_root_hands_the_command_none():
    base = {REPO_ROOT_ENV: "/primary", CALLER_REPO_ROOT_ENV: ""}
    env = child_environment(_GRANTED, base)
    assert REPO_ROOT_ENV not in env
    assert CALLER_REPO_ROOT_ENV not in env


def test_a_cli_started_another_way_leaves_the_repo_root_alone():
    env = child_environment(_GRANTED, {REPO_ROOT_ENV: "/set-by-caller"})
    assert env[REPO_ROOT_ENV] == "/set-by-caller"


@pytest.fixture
def stub_uv(tmp_path: Path) -> Path:
    """A `uv` that writes the environment it was started with, in place of the CLI."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "uv"
    stub.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n%s\\n" "${LOREGARDEN_CALLER_REPO_ROOT-unset}" '
        '"${LOREGARDEN_REPO_ROOT-unset}" > "$STUB_OUT"\n'
    )
    stub.chmod(0o755)
    return bin_dir


@pytest.mark.parametrize("caller_root", ["/a/worktree", None], ids=["set", "unset"])
def test_the_cli_script_records_the_callers_repo_root_before_defaulting_it(
    tmp_path, stub_uv, caller_root
):
    out = tmp_path / "out"
    env = {key: value for key, value in os.environ.items() if not key.startswith("LOREGARDEN_")}
    env.update({"PATH": f"{stub_uv}:{env['PATH']}", "STUB_OUT": str(out)})
    if caller_root is not None:
        env[REPO_ROOT_ENV] = caller_root
    subprocess.run(
        ["bash", str(OWN_CHECKOUT_ROOT / "scripts" / "loregarden-cli.sh"), "capacity"],
        env=env,
        check=True,
        timeout=60,
    )
    recorded, resolved = out.read_text().splitlines()
    assert recorded == (caller_root or "")
    # The CLI itself still resolves a root for its own database.
    if caller_root is None:
        assert (Path(resolved) / "scripts" / "loregarden-cli.sh").is_file()
    else:
        assert resolved == caller_root


def test_a_push_command_hands_its_recorded_instrument_and_selection_to_the_command(
    session, host, tmp_path
) -> None:
    """The real path: the row, the CLI, the lease, and the held command's environment."""
    del host
    make_workspace(session, slug="blobert")
    set_push_footprint(
        session,
        "blobert",
        FootprintSpec(
            "py-tests",
            DockerFootprint.LIGHT,
            instrument="--cov",
            instrument_for="changed lines under diff-cover",
            instrument_select="tests/api tests/core",
        ),
    )
    seen = tmp_path / "seen"
    # Not nested under whatever lease runs this suite (a pre-push holds one): the
    # parent defaults from the environment when the arguments are parsed.
    with mock.patch.dict(os.environ):
        os.environ.pop(capacity_cli.LEASE_ENV, None)
        args = _parse_capacity_run(
            [
                "--label",
                "push",
                "--workspace",
                "blobert",
                "--push-command",
                "py-tests",
                "--",
                "sh",
                "-c",
                f'printf "%s|%s" "$LOREGARDEN_INSTRUMENT" "$LOREGARDEN_INSTRUMENT_SELECT" > {seen}',
            ]
        )
        with (
            mock.patch.dict(os.environ, {capacity_cli.CALLER_CWD_ENV: str(tmp_path)}),
            mock.patch.object(capacity_cli.db_session, "init_db"),
            pytest.raises(SystemExit) as exited,
        ):
            capacity_cli._run(args)

        assert exited.value.code == 0
        assert seen.read_text() == "--cov|tests/api tests/core"


@pytest.mark.parametrize(("holding", "lines"), [(3, 3), (5, 4)])
def test_the_line_names_the_first_holders_and_counts_the_rest(holding, lines):
    """Three holders by name; beyond that one line says how many more, so a
    long line does not scroll the wait out of view."""
    granted = datetime.now(timezone.utc) - timedelta(minutes=5)
    front = [
        DockerLease(
            status=DockerLeaseStatus.HELD,
            holder_label=f"suite {index}",
            pool=CapacityPool.HOST,
            footprint=DockerFootprint.HEAVY,
            cpus=_HEAVY_CPUS,
            memory_mb=_HEAVY_MB,
            position=index,
            granted_at=granted + timedelta(seconds=index),
        )
        for index in range(holding)
    ]

    said = capacity_run._holder_lines(front)

    assert len(said) == lines
    named = [i for i in range(holding) if any(f"'suite {i}'" in line for line in said)]
    assert named == list(range(min(holding, 3)))
    if holding > 3:
        assert str(holding - 3) in said[-1]


def _fill_the_host(session) -> str:
    return docker_leases.reserve(
        session,
        holder_label="other push",
        footprint=DockerFootprint.CUSTOM,
        cpus=4.0,
        memory_mb=4096,
        pool=CapacityPool.HOST,
    ).lease_id


def _my_waiting_lease(session) -> DockerLease:
    return next(
        lease
        for lease in _leases(session)
        if lease.holder_label.startswith("pytest") and lease.status is DockerLeaseStatus.WAITING
    )


def test_a_wait_reaps_and_reprints_once_a_minute_and_sleeps_outside_a_transaction(
    session, host
) -> None:
    holder = _fill_the_host(session)
    clock = SimpleNamespace(now=0.0, sleeps=0)
    lines: list[str] = []

    def sleep(_seconds: float) -> None:
        assert not session.in_transaction(), "a wait must not hold a read open while it sleeps"
        clock.sleeps += 1
        clock.now += 30.0
        if clock.sleeps == 4:
            docker_leases.release_lease(session, holder)

    with mock.patch.object(
        capacity_run, "reap_docker_leases", wraps=capacity_run.reap_docker_leases
    ) as reap:
        reservation = acquire(
            session,
            _request(stall_seconds=3600),
            report=lines.append,
            sleep=sleep,
            clock=lambda: clock.now,
        )

    # Passes at 0, 30, 60 and 90s: the reap and the reprint are due only at 60.
    assert reap.call_count == 1
    assert len([line for line in lines if "waiting for host capacity" in line]) == 2
    lease = session.get(DockerLease, reservation.lease_id)
    assert reservation.granted
    assert reservation.position is None
    assert reservation.expires_at is not None
    assert reservation.expires_at == lease.expires_at.replace(tzinfo=timezone.utc)


def test_a_waiter_takes_room_freed_by_a_release_that_did_not_drain(
    session, host, isolated_db
) -> None:
    holder = _fill_the_host(session)
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        assert len(sleeps) < 3, "the waiter never took the room its holder left"
        if len(sleeps) == 1:
            with Session(isolated_db) as other:
                docker_leases.release_lease(other, holder, drain=False)

    # A clock that stands still: no reap comes due to do the waiter's draining for it.
    reservation = acquire(
        session,
        _request(stall_seconds=3600),
        report=lambda _line: None,
        sleep=sleep,
        clock=lambda: 0.0,
    )

    # Released during the first sleep, taken by the next pass's drain, seen by the one after.
    assert reservation.granted
    assert len(sleeps) == 2


@pytest.mark.parametrize("ending", ["ended", "vanished"])
def test_a_waiting_lease_someone_else_ends_stops_the_wait(
    session, host, isolated_db, ending
) -> None:
    _fill_the_host(session)

    def sleep(_seconds: float) -> None:
        mine = _my_waiting_lease(session)
        with Session(isolated_db) as other:
            if ending == "ended":
                docker_leases.release_lease(other, mine.id, drain=False)
            else:
                other.delete(other.get(DockerLease, mine.id))
                other.commit()

    with pytest.raises(CapacityNotGranted, match=f" {ending}.* while waiting$"):
        acquire(session, _request(stall_seconds=3600), report=lambda _line: None, sleep=sleep)
