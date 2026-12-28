"""A waiter is a place in line for a command, and the command can die first.

On 2026-12-14 three WAITING leases of 4 cpus / 8192 MB each sat at the head of
the capacity line ahead of two tree publishes and the push those publishes
needed. Every one named a live `holder_pid` and polled on schedule, so neither
of `_drop_abandoned_waiters`' tests could see them — and every one sat inside a
pre-push hook whose `git push` had been killed hours earlier. Twelve cpus of
demand with no consumer, on a strictly head-of-line queue
(lg-carry-product-3338).

So these tests are written around the one distinction that told the ghosts apart
from the live waiter: whether the command the reservation is *for* still exists.
The liveness seam is `pid_alive`, patched per-pid rather than wholesale, because
the property is that the asker's own pid and its launcher's are judged
separately — a patch that answered "dead" for both would pass on outcome while
saying nothing about which of the two was read.
"""

from __future__ import annotations

import ast
import json
import logging
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from loregarden.models.domain import (
    DockerFootprint,
    DockerLease,
    DockerLeaseEndReason,
    DockerLeaseStatus,
    InvariantReentry,
)
from loregarden.services import ghost_waiter_invariant, reconciliation
from loregarden.services.capacity import capacity_launcher, docker_leases, docker_reaper
from loregarden.services.ghost_waiter_invariant import WAITING_LEASES_NAME_A_LIVE_LAUNCHER
from loregarden.services.orphaned_temp_processes import ProcessRow
from sqlmodel import Session
from tests.capacity_ceiling import pin_docker_ceiling

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
#: Above macOS's PID_MAX of 99999: no process on this machine can hold it.
HOLDER_PID = 999_001
LAUNCHER_PID = 999_002
HOST_INFO = {"NCPU": 8, "MemTotal": 16763441152}


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="ceiling", autouse=True)
def ceiling_fixture(session):
    return pin_docker_ceiling(session)


class InfoOnly:
    """Serves `docker info` for the ceiling refresh; refuses a container probe."""

    def __call__(self, args):
        argv = list(args)
        if argv and argv[0] == "info":
            return subprocess.CompletedProcess(
                args=argv, returncode=0, stdout=json.dumps(HOST_INFO), stderr=""
            )
        raise AssertionError(f"a liveness probe ran when none should have: {argv}")


def _only_these_are_dead(*dead: int):
    """`pid_alive` answering per pid, so the two pids are told apart."""
    gone = set(dead)
    return lambda pid, *_args, **_kwargs: pid not in gone


def _fill_the_board(session) -> DockerLease:
    reservation = docker_leases.reserve(
        session,
        holder_label="holder",
        footprint=DockerFootprint.CUSTOM,
        cpus=8.0,
        memory_mb=8192,
    )
    assert reservation.granted
    lease = session.get(DockerLease, reservation.lease_id)
    lease.expires_at = NOW + timedelta(minutes=30)
    session.add(lease)
    session.commit()
    return lease


def _ghost_waiter(session, *, launcher_pid: int | None = LAUNCHER_PID) -> DockerLease:
    """A waiter polling on schedule, whose launcher may or may not be recorded."""
    _fill_the_board(session)
    queued = docker_leases.reserve(
        session,
        holder_label="pre-push server-tests · loregarden@fix/something",
        footprint=DockerFootprint.CUSTOM,
        cpus=4.0,
        memory_mb=4096,
        holder_pid=HOLDER_PID,
        launcher_pid=launcher_pid,
    )
    waiter = session.get(DockerLease, queued.lease_id)
    assert waiter.status is DockerLeaseStatus.WAITING
    waiter.requested_at = NOW - timedelta(hours=2)
    waiter.last_polled_at = NOW - timedelta(seconds=5)
    session.add(waiter)
    session.commit()
    return waiter


# ---- AC1: the reaper drops a waiter whose launching command is gone ----


def test_a_waiter_whose_launcher_is_gone_leaves_the_line_while_it_is_still_polling(
    session, monkeypatch
) -> None:
    waiter = _ghost_waiter(session)
    monkeypatch.setattr(docker_leases, "pid_alive", _only_these_are_dead(LAUNCHER_PID))
    monkeypatch.setattr(capacity_launcher, "pid_alive", _only_these_are_dead(LAUNCHER_PID))

    report = docker_reaper.reap_docker_leases(session, invoke=InfoOnly(), now=NOW)

    session.refresh(waiter)
    assert waiter.id in report.reclaimed
    assert waiter.status is DockerLeaseStatus.RELEASED
    assert waiter.end_reason is DockerLeaseEndReason.LAUNCHER_GONE


# ---- AC2: and says so, by label, with its own reason -------------------


def test_the_drop_is_logged_at_warning_with_the_label_and_its_own_reason(
    session, monkeypatch, caplog
) -> None:
    waiter = _ghost_waiter(session)
    monkeypatch.setattr(docker_leases, "pid_alive", _only_these_are_dead(LAUNCHER_PID))
    monkeypatch.setattr(capacity_launcher, "pid_alive", _only_these_are_dead(LAUNCHER_PID))

    with caplog.at_level(logging.WARNING, logger="loregarden.services.capacity.docker_reaper"):
        docker_reaper.reap_docker_leases(session, invoke=InfoOnly(), now=NOW)

    said = "\n".join(record.getMessage() for record in caplog.records)
    assert "pre-push server-tests · loregarden@fix/something" in said
    assert str(LAUNCHER_PID) in said
    session.refresh(waiter)
    assert waiter.end_reason is not DockerLeaseEndReason.ABANDONED


# ---- AC3: a live launcher keeps its place, however long the wait -------


def test_a_waiter_with_a_live_launcher_keeps_its_place_past_the_abandon_cutoff(
    session, monkeypatch
) -> None:
    """Both pids alive and polling on schedule: a long wait, not a ghost.

    The request time is two hours old, well past `docker_waiting_ttl_seconds`,
    which is the exact shape that used to drop a patient waiter.
    """
    waiter = _ghost_waiter(session)
    monkeypatch.setattr(docker_leases, "pid_alive", _only_these_are_dead())
    monkeypatch.setattr(capacity_launcher, "pid_alive", _only_these_are_dead())

    docker_reaper.reap_docker_leases(session, invoke=InfoOnly(), now=NOW)

    session.refresh(waiter)
    assert waiter.status is DockerLeaseStatus.WAITING
    assert waiter.end_reason is None


def test_a_waiter_that_recorded_no_launcher_is_never_judged_by_one(session, monkeypatch) -> None:
    """None is "could not be read", never "gone".

    Every lease written before the column existed reads back this way, and the
    other reading would empty the line on the first sweep after the migration.
    """
    waiter = _ghost_waiter(session, launcher_pid=None)
    # Everything is dead except the holder, so only a launcher read could drop it.
    monkeypatch.setattr(docker_leases, "pid_alive", _only_these_are_dead(LAUNCHER_PID))
    monkeypatch.setattr(capacity_launcher, "pid_alive", _only_these_are_dead(LAUNCHER_PID))

    docker_reaper.reap_docker_leases(session, invoke=InfoOnly(), now=NOW)

    session.refresh(waiter)
    assert waiter.status is DockerLeaseStatus.WAITING


# ---- AC5: the guard at the writer -------------------------------------


def test_a_reservation_records_the_command_it_is_for(session, monkeypatch) -> None:
    """`capacity run`'s own reservation carries a launcher pid.

    Read through `acquire`, not by calling the resolver: the defect was that
    nothing on the lease said what the reservation was for, and a resolver
    nobody passed to `reserve` would leave it exactly that way.
    """
    from loregarden.services.capacity import capacity_run

    monkeypatch.setattr(capacity_run, "resolve_launcher_pid", lambda: LAUNCHER_PID)
    report: list[str] = []
    reservation = capacity_run.acquire(
        session,
        capacity_run.CapacityRequest(
            label="pre-push server-tests",
            footprint=DockerFootprint.CUSTOM,
            cpus=1.0,
            memory_mb=1024,
        ),
        report=report.append,
    )

    lease = session.get(DockerLease, reservation.lease_id)
    assert lease.launcher_pid == LAUNCHER_PID


# ---- the resolver itself ----------------------------------------------


def _rows(*triples: tuple[int, int, str]) -> list[ProcessRow]:
    return [
        ProcessRow(pid=pid, ppid=ppid, uid=501, command=command) for pid, ppid, command in triples
    ]


def test_the_launcher_of_a_pre_push_hook_is_the_git_push_above_it() -> None:
    """The chain measured on the live board, with the push still in it."""
    rows = _rows(
        (5897, 5868, ".venv/bin/python -m loregarden capacity run --label pre-push"),
        (5868, 5636, "/bin/sh .lefthook/scripts/capacity-run.sh"),
        (5636, 16448, "/bin/sh /Users/x/loregarden/.git/hooks/pre-push origin"),
        (16448, 16445, "git push -u origin fix/thread-watches-every-child"),
        (16445, 1, 'sh -c (eval "$1") >"$2" 2>&1'),
    )

    assert capacity_launcher.resolve_launcher_pid(pid=5897, rows=rows) == 16448


def test_a_chain_that_stops_before_init_names_no_launcher(caplog) -> None:
    """`ps` dropped a row, so the topmost pid found is not the topmost pid.

    Naming a mid-chain process here is what would let the reaper drop a live
    waiter whose intermediate shell merely exited, so it names nothing and says
    it could not tell.
    """
    rows = _rows(
        (5897, 5868, ".venv/bin/python -m loregarden capacity run"),
        (5868, 5636, "/bin/sh .lefthook/scripts/capacity-run.sh"),
    )

    with caplog.at_level(logging.WARNING, logger="loregarden.services.capacity.capacity_launcher"):
        assert capacity_launcher.resolve_launcher_pid(pid=5897, rows=rows) is None

    assert "could not walk pid 5897 to init" in caplog.text


def test_a_chain_that_reaches_init_with_no_launcher_in_it_names_the_topmost() -> None:
    """An interactive shell: the topmost ancestor below init, which outlives the work."""
    rows = _rows(
        (5897, 5868, ".venv/bin/python -m loregarden capacity run"),
        (5868, 1639, "/bin/sh .lefthook/scripts/capacity-run.sh"),
        (1639, 1, "-zsh"),
    )

    assert capacity_launcher.resolve_launcher_pid(pid=5897, rows=rows) == 1639


def test_a_process_table_with_a_cycle_in_it_terminates() -> None:
    """Two reads of `ps` can disagree; a reservation must not hang on it."""
    rows = _rows((10, 11, "a"), (11, 10, "b"))

    assert capacity_launcher.resolve_launcher_pid(pid=10, rows=rows) is None


def test_no_reservation_fails_because_the_process_table_could_not_be_read(
    monkeypatch, caplog
) -> None:
    def explode() -> list[ProcessRow]:
        raise RuntimeError("ps exited 1")

    monkeypatch.setattr(capacity_launcher, "list_processes", explode)

    with caplog.at_level(logging.WARNING, logger="loregarden.services.capacity.capacity_launcher"):
        assert capacity_launcher.resolve_launcher_pid() is None

    assert "cannot read the process table" in caplog.text


# ---- AC4: the invariant ------------------------------------------------


def test_the_invariant_finds_a_ghost_waiter_and_its_repair_drops_it(session, monkeypatch) -> None:
    waiter = _ghost_waiter(session)
    monkeypatch.setattr(docker_leases, "pid_alive", _only_these_are_dead(LAUNCHER_PID))
    monkeypatch.setattr(capacity_launcher, "pid_alive", _only_these_are_dead(LAUNCHER_PID))

    violations = ghost_waiter_invariant.ghost_waiters(session)
    assert [v.subject_id for v in violations] == [waiter.id]
    assert "pre-push server-tests" in violations[0].detail

    assert ghost_waiter_invariant.drop_ghost_waiters(session, violations) == 1
    session.refresh(waiter)
    assert waiter.status is DockerLeaseStatus.RELEASED
    assert waiter.end_reason is DockerLeaseEndReason.LAUNCHER_GONE


def test_the_repair_rechecks_a_waiter_whose_launcher_came_back(session, monkeypatch) -> None:
    """Detect and repair are separated by a whole pass; the pid may be recycled."""
    waiter = _ghost_waiter(session)
    monkeypatch.setattr(docker_leases, "pid_alive", _only_these_are_dead(LAUNCHER_PID))
    monkeypatch.setattr(capacity_launcher, "pid_alive", _only_these_are_dead(LAUNCHER_PID))
    violations = ghost_waiter_invariant.ghost_waiters(session)
    assert violations

    monkeypatch.setattr(capacity_launcher, "pid_alive", _only_these_are_dead())
    assert ghost_waiter_invariant.drop_ghost_waiters(session, violations) == 0

    session.refresh(waiter)
    assert waiter.status is DockerLeaseStatus.WAITING


def test_the_invariant_is_registered_and_scheduled() -> None:
    from loregarden.services.invariant_registry import INVARIANTS

    assert WAITING_LEASES_NAME_A_LIVE_LAUNCHER in INVARIANTS
    assert WAITING_LEASES_NAME_A_LIVE_LAUNCHER.reentry is InvariantReentry.EXPECTED
    assert WAITING_LEASES_NAME_A_LIVE_LAUNCHER.expected_because
    names = [
        getattr(step, "invariant", None) and step.invariant.name
        for step in reconciliation.PERIODIC_STEPS
    ]
    assert WAITING_LEASES_NAME_A_LIVE_LAUNCHER.name in names


# ---- prevention: no writer may spell liveness itself -------------------


def test_the_reaper_reads_a_launcher_only_through_the_shared_predicate() -> None:
    """One place decides what "the launcher is gone" means.

    The ghosts existed because waiter liveness was spelled as `holder_pid` in
    two places and as nothing at all in the third. A second spelling here — a
    direct `pid_alive(lease.launcher_pid)` in the reaper or the invariant —
    would drift from `launcher_dead`'s None handling, and the first sweep after
    the migration would drop every waiter written before the column existed.
    """
    for module in (docker_reaper, ghost_waiter_invariant):
        path = Path(module.__file__)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        direct = [
            call
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id in {"pid_alive", "launcher_gone"}
            and any(
                isinstance(arg, ast.Attribute) and arg.attr == "launcher_pid" for arg in call.args
            )
        ]
        assert not direct, (
            f"{path.name} reads launcher liveness itself at line "
            f"{direct[0].lineno}; call launcher_dead(lease) instead"
        )
