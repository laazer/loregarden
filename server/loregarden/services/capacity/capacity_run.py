"""Run one command while holding machine capacity: reserve, wait, run, release.

What `loregarden capacity run` does, and what a pre-push hook uses to stop
three repositories' test suites landing on one machine at once. The ledger
itself is `docker_leases`; this is a holder that blocks, which an MCP handler
may not but a shell process may.

**Waiting is polling.** The process keeps its own place in line alive (a
served poll is what the abandonment sweep looks for), drains the queue itself,
and runs a reap pass now and then — so a holder that died is reclaimed even
when the control-plane server, whose timer normally does that, is not running.

**Holding is a heartbeat.** A background thread renews the lease well inside
its TTL. The lease also names this process's pid, so a SIGKILL that skips the
`finally` still frees the capacity on the next sweep rather than at TTL. The
heartbeat vouches for this process, not for the command, so `capacity_activity`
samples the command's CPU beside it and a hung one is named to whoever waits.

**Waiting has no deadline; a stalled line does.** Six heavy suites queued
behind a seventh is an orderly line that takes hours to drain, and giving up the
place in it because the clock ran out is a failure nobody caused. So the limit
is on the line *not moving*: the clock restarts whenever a lease ahead of this
one ends, or a holder ahead is seen working (`seconds_since_working`: its command
used CPU, or reported progress). Only a line with neither for `stall_seconds`
gives up — and it says so as `CapacityQueueStalled`, naming who is holding, so it
is never mistaken for the ledger failing. On 2026-11-25 ends alone were counted,
and a push at the head of the line lost its place after 3h50m behind a suite and
a mutation run that were both working.

A holder nothing measured (an older wrapper, the docker pool, a sampler that
stopped) is neither working nor idle: it does not restart the clock, so the line
behind it lasts `stall_seconds` from the last time something ahead ended. One
working holder is enough, whatever the others are doing: a release of its grant
is what the line waits for, and a hung one beside it is named on every line.

**A holder that spins forever is bounded by its own age.** Its activity counts
for the first four hours of its hold (`WORKING_HOLD_COUNTS_SECONDS`), so the line
gives up `stall_seconds` after that, at five hours by default.

**Failing to get capacity raises**, with the reason. Running the command
anyway is the caller's decision to make — the pre-push wrapper asks the person
at the keyboard — never this module's.
"""

from __future__ import annotations

import logging
import os
import resource
import shutil
import signal
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from loregarden.models.domain import (
    CapacityClass,
    CapacityPool,
    DockerFootprint,
    DockerGrantState,
    DockerHolderKind,
    DockerLease,
    DockerLeaseEndReason,
    DockerLeaseStatus,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.capacity.capacity_activity import (
    WORKING_HOLD_COUNTS_SECONDS,
    CpuSync,
    describe_hang,
    lease_activity,
    past_counting,
    seconds_since_working,
)
from loregarden.services.capacity.capacity_children import reserve_child

# `child_environment` and the variable names it writes moved to
# `capacity_environment` so `gate_capacity` — and from lg-milestone-that-1238 the
# land guard behind it — can hand a child its grant without importing the
# queue-waiting machinery below, which reaches `docker_reaper` and from there the
# orchestrator. Re-exported here because the environment a held command gets is
# part of what "run this under a lease" means, and this module is where callers
# ask for that.
from loregarden.services.capacity.capacity_environment import (  # noqa: F401
    CALLER_REPO_ROOT_ENV,
    REPO_ROOT_ENV,
    WORKERS_ENV,
    child_environment,
)
from loregarden.services.capacity.capacity_label import parse_holder_label
from loregarden.services.capacity.capacity_launcher import resolve_launcher_pid
from loregarden.services.capacity.capacity_line import leases_ahead
from loregarden.services.capacity.capacity_progress import (
    PROGRESS_ENV,
    ProgressSync,
    describe_progress,
    format_seconds,
)
from loregarden.services.capacity.docker_capacity import resolve_weights
from loregarden.services.capacity.docker_leases import (
    DockerReservation,
    drain_waiters,
    refresh_ceiling,
    release_lease,
    renew_lease,
    reserve,
)
from loregarden.services.capacity.docker_ledger import (
    CHARGED_POOLS,
    OCCUPYING,
    as_utc,
    load_pool,
    pool_ceiling,
)
from loregarden.services.capacity.docker_poll_guard import note_poll
from loregarden.services.capacity.docker_reaper import reap_docker_leases
from loregarden.services.capacity.docker_wait_estimate import (
    UNKNOWN_WAIT,
    WaitEstimate,
    estimate_waits,
    poll_interval_for,
)
from loregarden.services.capacity.host_pressure import HostReading, sample_host
from loregarden.services.signal_relay import SignalRelay, Terminated
from loregarden.services.sweep_limit import sweep_holder
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, func, select

logger = logging.getLogger(__name__)

#: How often a waiting process runs a reap pass of its own. The server's timer
#: does this every 30s when it is up; this is the floor when it is not.
_REAP_INTERVAL_SECONDS = 60.0

#: How often a waiter repeats its place in line when nothing about it changed.
#: The line used to be printed once, on change, and then nothing for as long as
#: an hour-long suite ahead kept running — which reads exactly like a hang.
_REPRINT_SECONDS = 60.0

#: How many holders a queue line names. The line is about this waiter; the
#: board lists every holder.
_HOLDERS_NAMED = 3

Report = Callable[[str], None]
SessionFactory = Callable[[], Session]


#: How long the line may go with nothing ahead ending or being seen working. An
#: unmeasured suite can legitimately take longer (16 to 121 minutes, 2026-11-25),
#: but nothing tells it from a hung one, and a hung one is noticed within the hour.
DEFAULT_STALL_SECONDS = 3600.0


class CapacityNotGranted(RuntimeError):
    """The ledger refused or could not be read."""


class CapacityQueueStalled(CapacityNotGranted):
    """Still in line, but nothing ahead has ended or been seen working for `stall_seconds`.

    Not a ledger failure: the ledger answered every poll. A subclass so a caller
    that only knows "capacity was not granted" still stops, and one that can say
    more — the CLI's exit code, the pre-push wrapper's message — does.
    """


@dataclass(frozen=True)
class CapacityRequest:
    label: str
    pool: CapacityPool = CapacityPool.HOST
    footprint: DockerFootprint = DockerFootprint.CUSTOM
    cpus: float = 0.0
    memory_mb: int = 0
    #: Give up the place in line when nothing ahead of it has ended, or been
    #: seen working, for this long. Time spent in a line that is moving never
    #: counts. Zero waits only for an immediate grant.
    stall_seconds: float = DEFAULT_STALL_SECONDS
    ttl_seconds: int | None = None
    workspace_id: str | None = None
    #: Nest under this lease: draw on its grant first, never wait in line.
    parent_lease_id: str | None = None
    #: The parent was found from the caller's agent run, not named by it. A child
    #: that parent cannot cover then joins the ordinary line, as it did before it
    #: was found, rather than failing a command nobody asked to nest.
    parent_derived: bool = False
    #: A sweep waits for its repository's one sweep slot (`sweep_limit`).
    capacity_class: CapacityClass = CapacityClass.ORDINARY
    #: The repository's git common directory; required for a sweep.
    repo_key: str = ""
    #: Join the priority tier, ahead of every normal waiter, for this reason
    #: (`capacity_priority`). Empty joins the normal line. A nested claim never
    #: waits, so it has no use for one.
    priority_reason: str = ""

    def __post_init__(self) -> None:
        if self.capacity_class is CapacityClass.SWEEP and not self.repo_key:
            raise ValueError("a sweep needs repo_key: the slot is one per repository")


def fit_to_ceiling(session: Session, request: CapacityRequest, report: Report) -> tuple[float, int]:
    """The price to claim: the footprint's, or the whole pool when the machine is smaller.

    A per-repo footprint is chosen once and pushed from machines of every size.
    On one smaller than the footprint the claim could never be granted, and
    every push would stop at a prompt. Claiming the whole pool instead keeps the
    property that matters — nothing else heavy runs alongside — and says so.
    An unmeasurable pool is left alone: `reserve` refuses it with the reason.
    """
    cpus, memory_mb = resolve_weights(
        request.footprint, cpus=request.cpus, memory_mb=request.memory_mb
    )
    for pool in CHARGED_POOLS[request.pool]:
        ceiling = pool_ceiling(load_pool(session, pool))
        if not ceiling.known:
            ceiling = refresh_ceiling(session, pool_name=pool)
        if not ceiling.known or (cpus <= ceiling.cpus and memory_mb <= ceiling.memory_mb):
            continue
        fitted = (min(cpus, ceiling.cpus), min(memory_mb, ceiling.memory_mb))
        report(
            f"capacity: {cpus:g} cpus / {memory_mb} MB is more than this machine's whole "
            f"{pool.value} pool ({ceiling.cpus:g} cpus / {ceiling.memory_mb} MB); "
            f"claiming {fitted[0]:g} cpus / {fitted[1]} MB instead."
        )
        cpus, memory_mb = fitted
    return cpus, memory_mb


def acquire(
    session: Session,
    request: CapacityRequest,
    *,
    report: Report,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> DockerReservation:
    """Hold capacity for `request`, waiting in line if need be. Raises when it cannot."""
    cpus, memory_mb = fit_to_ceiling(session, request, report)
    if request.parent_lease_id:
        child = reserve_child(
            session,
            parent_lease_id=request.parent_lease_id,
            holder_label=f"{request.label} · pid {os.getpid()}",
            footprint=request.footprint,
            cpus=cpus,
            memory_mb=memory_mb,
            pool=request.pool,
            ttl_seconds=request.ttl_seconds,
            workspace_id=request.workspace_id,
            holder_pid=os.getpid(),
        )
        if child.granted:
            return child
        if not request.parent_derived:
            raise CapacityNotGranted(f"{child.error_kind}: {child.message}")
        report(
            f"capacity: the agent run's lease could not cover this ({child.error_kind}: "
            f"{child.message}); joining the ordinary line instead."
        )
    reservation = reserve(
        session,
        # The pid makes the label unique per process. Without it two pushes from
        # the same branch are one request to `_pending_duplicate`, which hands
        # both the same place in line — and then the same grant.
        holder_label=f"{request.label} · pid {os.getpid()}",
        footprint=request.footprint,
        cpus=cpus,
        memory_mb=memory_mb,
        ttl_seconds=request.ttl_seconds,
        holder_kind=DockerHolderKind.AD_HOC,
        workspace_id=request.workspace_id,
        holder_pid=os.getpid(),
        # The command this reservation is for, resolved now: an orphaned hook's
        # chain no longer names the `git push` that died (capacity_launcher).
        launcher_pid=resolve_launcher_pid(),
        pool=request.pool,
        capacity_class=request.capacity_class,
        repo_key=request.repo_key,
        priority_reason=request.priority_reason,
    )
    if reservation.state is DockerGrantState.REJECTED:
        raise CapacityNotGranted(f"{reservation.error_kind}: {reservation.message}")
    if reservation.granted:
        return reservation
    return _wait_in_line(session, reservation, request, report=report, sleep=sleep, clock=clock)


def _wait_in_line(
    session: Session,
    reservation: DockerReservation,
    request: CapacityRequest,
    *,
    report: Report,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> DockerReservation:
    try:
        return _poll_until_granted(
            session, reservation, request, report=report, sleep=sleep, clock=clock
        )
    except (KeyboardInterrupt, Terminated):
        # Stopped while queued: leave the line now rather than sitting at its
        # head until the abandonment sweep notices nobody is polling.
        release_lease(session, reservation.lease_id, reason=DockerLeaseEndReason.ABANDONED)
        raise


def _poll_until_granted(
    session: Session,
    reservation: DockerReservation,
    request: CapacityRequest,
    *,
    report: Report,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> DockerReservation:
    joined_at = moved_at = clock()
    last_reap = clock()
    last_line = ""
    said_at: float | None = None
    ahead_of_us: set[str] = set()
    while True:
        session.expire_all()
        lease = session.get(DockerLease, reservation.lease_id)
        if lease is None or lease.status not in (DockerLeaseStatus.WAITING, *OCCUPYING):
            reason = "vanished" if lease is None else f"ended ({lease.end_reason})"
            raise CapacityNotGranted(f"lease {reservation.lease_id} {reason} while waiting")
        if lease.status in OCCUPYING:
            reservation.state = DockerGrantState.GRANTED
            reservation.position = None
            reservation.expires_at = as_utc(lease.expires_at)
            return reservation

        front = leases_ahead(session, lease)
        if ahead_of_us - front.keys():
            # Something that stood between this lease and capacity has ended:
            # the line is moving, however long it still is.
            moved_at = clock()
        ahead_of_us = set(front)
        working = seconds_since_working(front.values(), now=utcnow())
        if working is not None:
            # A holder at work is the line being alive, as of when it was last seen.
            moved_at = max(moved_at, clock() - working)
        if clock() - moved_at >= request.stall_seconds:
            message = _stall_message(session, lease, front, stalled=clock() - moved_at)
            release_lease(session, lease.id, reason=DockerLeaseEndReason.ABANDONED)
            raise CapacityQueueStalled(message)

        note_poll(session, lease, min_interval=0)
        if clock() - last_reap >= _REAP_INTERVAL_SECONDS:
            reap_docker_leases(session)
            last_reap = clock()
        drain_waiters(session)

        estimate = estimate_waits(session).get(lease.id, UNKNOWN_WAIT)
        line = _sweep_line(session, lease) or _queue_line(session, lease, estimate)
        now = clock()
        if line != last_line or said_at is None or now - said_at >= _REPRINT_SECONDS:
            report(f"{line} · waited {format_seconds(now - joined_at)}")
            for holder in _holder_lines(front.values()):
                report(holder)
            last_line = line
            said_at = now
        session.commit()  # end any read transaction before sleeping on it
        stall_left = request.stall_seconds - (clock() - moved_at)
        sleep(max(1.0, min(poll_interval_for(estimate), stall_left)))


def _stall_message(
    session: Session, lease: DockerLease, front: Mapping[str, DockerLease], *, stalled: float
) -> str:
    ahead = sum(1 for other in front.values() if other.status is DockerLeaseStatus.WAITING)
    estimate = estimate_waits(session).get(lease.id, UNKNOWN_WAIT)
    now = utcnow()
    holders = _holders_suspect_first(front.values(), now=now)
    if holders:
        suspect = holders[0]
        granted = as_utc(suspect.granted_at)
        held = f" for {(now - granted).total_seconds():.0f}s" if granted else ""
        holding = (
            f"'{suspect.holder_label}' has held {suspect.cpus:g} cpus{held}, "
            f"{_why_it_did_not_count(suspect, now=now)}"
        )
    else:
        holding = "nothing is holding capacity"
    return (
        f"still queued for {lease.pool.value} capacity — {ahead} ahead, "
        f"{estimate.describe()} — but nothing ahead has finished or been seen working "
        f"for {stalled:.0f}s ({holding}); gave up the place in line. The ledger is answering: "
        "the line stopped moving."
    )


def _why_it_did_not_count(holder: DockerLease, *, now: datetime) -> str:
    """What was known of the holder a line stalled behind, so nobody has to guess."""
    activity = lease_activity(holder, now=now)
    if activity is None:
        return "whether it is working is not measured"
    if past_counting(holder, now=now) and not activity.looks_hung:
        return (
            "still working, but past the "
            f"{format_seconds(WORKING_HOLD_COUNTS_SECONDS)} its activity counts for"
        )
    return describe_hang(holder, now=now) or (
        f"no CPU use or progress for {format_seconds(activity.idle_seconds)}"
    )


def _holders_suspect_first(front: Iterable[DockerLease], *, now: datetime) -> list[DockerLease]:
    """Who is holding: any that looks hung first, as the likely reason, then the oldest."""
    return sorted(
        (lease for lease in front if lease.status in OCCUPYING),
        key=lambda lease: (not describe_hang(lease, now=now), as_utc(lease.granted_at) or now),
    )


def _queue_line(session: Session, lease: DockerLease, estimate: WaitEstimate) -> str:
    ahead = session.exec(
        select(func.count())
        .select_from(DockerLease)
        .where(
            DockerLease.status == DockerLeaseStatus.WAITING,
            col(DockerLease.position) < lease.position,
        )
    ).one()
    return (
        f"capacity: waiting for {lease.pool.value} capacity — {ahead} ahead, {estimate.describe()}"
    )


def _sweep_line(session: Session, lease: DockerLease) -> str | None:
    """Why a sweep waits when the reason is another sweep, not room: who that is."""
    holder = sweep_holder(session, lease)
    if holder is None:
        return None
    label = parse_holder_label(holder.holder_label, pid=holder.holder_pid)
    state = "holds" if holder.status in OCCUPYING else "is ahead in line for"
    return (
        f"capacity: sweep waiting — one sweep per repository, and '{label.what}' "
        f"on {label.branch or label.worktree or 'an unnamed branch'} "
        f"(pid {label.pid if label.pid is not None else 'unknown'}) {state} "
        f"{Path(lease.repo_key).name or lease.repo_key}'s sweep slot"
    )


def _holder_lines(front: Iterable[DockerLease]) -> list[str]:
    """What the line is waiting on, and how far each holder has got."""
    now = datetime.now(timezone.utc)
    holders = _holders_suspect_first(front, now=now)
    lines = []
    for holder in holders[:_HOLDERS_NAMED]:
        granted = as_utc(holder.granted_at)
        held = f"held {format_seconds((now - granted).total_seconds())}" if granted else "held"
        progress = describe_progress(
            holder.progress_step, holder.progress_done, holder.progress_total
        )
        said = ", ".join(part for part in (progress, describe_hang(holder, now=now)) if part)
        lines.append(
            f"capacity:   ahead: '{holder.holder_label or 'unlabelled'}' {held}"
            + (f" — {said}" if said else "")
        )
    if len(holders) > _HOLDERS_NAMED:
        lines.append(f"capacity:   … and {len(holders) - _HOLDERS_NAMED} more holding")
    return lines


class _Heartbeat:
    """Renews the lease from a thread of its own while the command runs."""

    def __init__(
        self, session_factory: SessionFactory, lease_id: str, interval: float, report: Report
    ) -> None:
        self._session_factory = session_factory
        self._lease_id = lease_id
        self._interval = interval
        self._report = report
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="capacity-heartbeat", daemon=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=self._interval + 5)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                with self._session_factory() as session:
                    renewed = renew_lease(session, self._lease_id)
            except SQLAlchemyError as exc:
                # Transient (a locked database) is the common case; the next beat
                # retries, and the TTL is three beats long.
                self._report(f"capacity: could not renew lease {self._lease_id}: {exc}")
                continue
            if renewed is None:
                self._report(
                    f"capacity: lease {self._lease_id} was reclaimed while the command runs; "
                    "it is no longer holding capacity."
                )
                return


def run_holding(
    session_factory: SessionFactory,
    request: CapacityRequest,
    command: Sequence[str],
    *,
    report: Report,
    started_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
    heartbeat_seconds: float | None = None,
    cwd: Path | None = None,
    run_timeout: float | None = None,
) -> int:
    """Run `command` under a lease and return its exit status (128+N for signal N).

    A SIGTERM or SIGHUP before the command starts gives the place in line back
    and returns 128+N without starting it; once it runs, they are forwarded to it.
    """
    joined = time.monotonic()
    with SignalRelay() as relay:
        try:
            with session_factory() as session:
                reservation = acquire(session, request, report=report)
        except Terminated as stopped:
            return 128 + stopped.signum
        waited = time.monotonic() - joined
        lease_id = reservation.lease_id
        report(
            f"capacity: holding {reservation.cpus:g} cpus / {reservation.memory_mb} MB ({lease_id})"
            f" after waiting {format_seconds(waited)}"
        )
        ttl = (
            reservation.expires_at - datetime.now(timezone.utc)
            if reservation.expires_at is not None
            else None
        )
        interval = heartbeat_seconds or max(1.0, ttl.total_seconds() / 3 if ttl else 60.0)
        progress_dir = Path(tempfile.mkdtemp(prefix="lg-progress-"))
        progress_file = progress_dir / "progress.json"
        env = child_environment(reservation, environ or os.environ)
        env[PROGRESS_ENV] = str(progress_file)
        code: int | None = None
        ran_from = time.monotonic()
        used_before = _child_cpu_seconds()
        try:
            with (
                _Heartbeat(session_factory, lease_id, interval, report),
                ProgressSync(session_factory, lease_id, progress_file, report),
                CpuSync(session_factory, lease_id, report),
            ):
                if started_file is not None:
                    started_file.touch()
                code = relay.run(command, env, cwd, timeout=run_timeout)
        except Terminated as stopped:
            code = 128 + stopped.signum
        finally:
            # Utilisation only decides a failed command's end; a pass skips the wait.
            reading = sample_host(measure_cpu=code not in (0, None))
            ending = classify_end(code, forwarded=relay.forwarded, reading=reading)
            _release(session_factory, lease_id, report, ending=ending)
            # A temp dir left behind costs disk; a cleanup that raises would cost the run's status.
            shutil.rmtree(progress_dir, ignore_errors=True)
        report(
            f"capacity: '{request.label}' exited {code} after waiting {format_seconds(waited)}"
            f" and running {format_seconds(time.monotonic() - ran_from)}"
            f"{_use_of_grant(used_before, ran_from, reservation.cpus)}"
        )
        if relay.timed_out:
            report(
                f"capacity: '{request.label}' outlived its run timeout of "
                f"{format_seconds(run_timeout or 0)} and was stopped (exit {code}); "
                "time spent in line did not count against it"
            )
        if ending.reason is DockerLeaseEndReason.CAPACITY_KILLED:
            report(
                f"capacity: CAPACITY-KILLED — {ending.why} ({ending.reading.describe()}; lease "
                f"{lease_id}). This red is the machine, not evidence about the code: rerun it "
                "when the host has room."
            )
        elif ending.reading.error and code:
            report(f"capacity: could not read the host as it ended ({ending.reading.error})")
    return code


def _child_cpu_seconds() -> float:
    """Cpu time of every descendant that has ended and been waited for."""
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def _use_of_grant(used_before: float, ran_from: float, granted_cpus: float) -> str:
    """What the command used of its grant, and a smaller ask when that was under half.

    A grant is what others queue behind. In 3 days 22 of 138 heavy holds ended
    within two minutes, most of them another repo's push hooks or a docs-only push.
    """
    elapsed = time.monotonic() - ran_from
    if elapsed < 1:
        return ""
    average = (_child_cpu_seconds() - used_before) / elapsed
    said = f", on {average:.1f} of {granted_cpus:g} cpus"
    return f"{said} (ask for fewer next time: --cpus)" if average < granted_cpus / 2 else said


#: Exit statuses with which a shell reports it could not run the command at all:
#: 126 found but not executable, 127 not found.
_NOT_RUN_STATUSES = (126, 127)


#: Signals the host sends a process it is reclaiming room from: the memory
#: killer's SIGKILL, and the SIGTERM a supervisor sends first. Counted only when
#: this process did not relay them, so an operator's stop is not one.
_HOST_KILL_SIGNALS = (signal.SIGKILL, signal.SIGTERM)


@dataclass(frozen=True)
class LeaseEnding:
    reason: DockerLeaseEndReason
    code: int | None
    reading: HostReading
    #: Why it is CAPACITY_KILLED, in words; empty otherwise.
    why: str = ""


def classify_end(code: int | None, *, forwarded: int | None, reading: HostReading) -> LeaseEnding:
    """How the lease ended, for the board and for what the wait estimator learns.

    A command that never ran — the shell could not find it, or `Popen` raised
    before there was a status — releases within a second, and counting that as
    a clean hold teaches every waiter behind the next real run to expect it in
    seconds. A real run that happens to end 127 is lost as one sample, which is
    the cheap direction to be wrong in.

    A command the host killed (a SIGKILL or SIGTERM nobody relayed), or one that
    failed while the host was at its limit, is CAPACITY_KILLED: its status says
    nothing about the code, and its hold time measures nothing. A failure with
    the host readable and below its limit is an ordinary RELEASED red.
    """
    if code is None or code in _NOT_RUN_STATUSES:
        return LeaseEnding(DockerLeaseEndReason.COMMAND_NOT_RUN, code, reading)
    killed_by = code - 128 if code > 128 else None
    if killed_by in _HOST_KILL_SIGNALS and forwarded is None:
        why = f"the command died of {signal.Signals(killed_by).name}, which nothing here sent it"
        return LeaseEnding(DockerLeaseEndReason.CAPACITY_KILLED, code, reading, why)
    if code != 0 and forwarded is None and reading.at_limit:
        why = f"the command failed (exit {code}) while the host was at its limit"
        return LeaseEnding(DockerLeaseEndReason.CAPACITY_KILLED, code, reading, why)
    return LeaseEnding(DockerLeaseEndReason.RELEASED, code, reading)


def _release(
    session_factory: SessionFactory,
    lease_id: str,
    report: Report,
    *,
    ending: LeaseEnding,
) -> None:
    try:
        with session_factory() as session:
            lease = session.get(DockerLease, lease_id)
            if lease is not None:
                lease.exit_code = ending.code
                lease.host_memory_available_pct = ending.reading.memory_available_pct
                lease.host_load_per_cpu = ending.reading.load_per_cpu
                session.add(lease)
                session.commit()
            release_lease(session, lease_id, reason=ending.reason)
    except SQLAlchemyError as exc:
        report(
            f"capacity: could not release lease {lease_id} ({exc}); it names pid {os.getpid()}, "
            "so the next reap sweep reclaims it once this process exits."
        )
