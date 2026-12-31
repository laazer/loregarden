"""A held command past its time limit keeps going while it makes progress, and says so.

A fixed limit cannot tell slow from hung. On 2026-12-30 one stopped a landing
94% through 300 test files with nothing failed, because the machine was at load
10 per cpu. So past its limit a run is stopped only once nothing in it has
finished for `STALL_SECONDS`; a run has a finite number of tests, so one that
keeps finishing them ends by itself.

An extension is announced, never silent. Whoever extends (`wall_limit.py` in a
hook, or land verification) leaves a marker beside the command's progress file.
The process holding the lease copies it onto the row (`ProgressSync`), and the
server's timer here tells every open client. The row is the hand-over because a
push's holder is a CLI process with no way to reach the server's sockets.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from loregarden.core.periodic import run_every
from loregarden.db.session import engine
from loregarden.models.domain import DockerLease, DockerLeaseStatus
from loregarden.services.capacity.capacity_progress import describe_progress, extension_marker
from loregarden.websocket_events import emit_time_limit_extended
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How long nothing may finish, past the limit, before a run counts as hung. Above
#: the suite's 300s per-test timeout, so one slow test never reads as a stall.
#: `server-tests.sh` carries the same number for the hook's own limit.
STALL_SECONDS = 600
#: How many times its limit a command may run on its printing alone.
MOST_LIMITS = 3
#: How often a running command's output is measured.
_LOOK_SECONDS = 15.0

_ANNOUNCE_INTERVAL_SECONDS = 10.0


def last_report(progress: Path | None) -> int | None:
    """When ``progress`` was last written, in nanoseconds; None when it never was."""
    if progress is None:
        return None
    try:
        return progress.stat().st_mtime_ns
    except FileNotFoundError:  # silent-ok: None is the answer, and callers do not extend on it
        return None


def seconds_until_stalled(progress: Path | None, *, before: int | None) -> float:
    """How much longer a run past its limit may go; 0 when it has stalled or never reported.

    ``before`` is `last_report` from just before the command started. Whoever runs
    it writes the file too, to name the step, and that says nothing about whether
    the command is getting anywhere.
    """
    reported_at = last_report(progress)
    if reported_at is None or reported_at == before:
        return 0.0
    return max(0.0, STALL_SECONDS - (time.time() - reported_at / 1e9))


def mark_extended(progress: Path) -> None:
    """Record that the run reporting to ``progress`` was let past its limit."""
    extension_marker(progress).touch()


class Deadline:
    """When a command is stopped: at ``limit`` seconds, or later while it gets somewhere.

    Reporting to ``progress`` counts, and so does printing. Only loregarden's own
    suite reports, so every other project's was stopped at the limit however well
    it was going: loremaker's was 40 minutes into a usual 10 on 2026-12-31, still
    passing tests on a quarter of a cpu. Printing alone buys no more than
    `MOST_LIMITS` times the limit, because a command stuck in a loop prints too.
    """

    def __init__(self, progress: Path | None, *, limit: float) -> None:
        self._progress = progress
        self._before = last_report(progress)
        self._started = time.monotonic()
        self._limit = limit
        self._until = self._started + limit
        self._printed = 0
        self._printed_at: float | None = None

    def next_look(self) -> float:
        """How long to wait before asking `goes_on`: often enough to see it print."""
        return min(_LOOK_SECONDS, max(0.0, self._until - time.monotonic()))

    def goes_on(self, *, printed: int) -> bool:
        """Whether a command that has written ``printed`` bytes so far may keep running."""
        now = time.monotonic()
        if printed > self._printed:
            self._printed, self._printed_at = printed, now
        if now < self._until:
            return True
        more = max(
            seconds_until_stalled(self._progress, before=self._before), self._until_quiet(now)
        )
        if more <= 0:
            return False
        self._until = now + more
        if self._progress is not None:
            mark_extended(self._progress)
        return True

    def _until_quiet(self, now: float) -> float:
        if self._printed_at is None:
            return 0.0
        most = self._started + MOST_LIMITS * self._limit
        return min(self._printed_at + STALL_SECONDS, most) - now


class ExtensionAnnouncer:
    """Tells clients once about each held lease whose limit was extended."""

    def __init__(self) -> None:
        self._announced: set[str] = set()

    def tick(self) -> None:
        with Session(engine) as session:
            self.announce(session)

    def announce(self, session: Session) -> None:
        extended = session.exec(
            select(DockerLease).where(
                DockerLease.status == DockerLeaseStatus.HELD,
                col(DockerLease.time_limit_extended_at).is_not(None),
            )
        ).all()
        for lease in extended:
            if lease.id in self._announced:
                continue
            progress = describe_progress(
                lease.progress_step, lease.progress_done, lease.progress_total
            )
            logger.warning(
                "%s passed its time limit and is still making progress (%s); limit extended",
                lease.holder_label,
                progress,
            )
            emit_time_limit_extended(
                lease.id, label=lease.holder_label, progress=progress, ticket_id=lease.ticket_id
            )
        # Only what is still held is kept, so the set never outgrows the ledger's live rows.
        self._announced = {lease.id for lease in extended}


def start_time_extension_loop() -> asyncio.Task:
    return asyncio.create_task(
        run_every(
            _ANNOUNCE_INTERVAL_SECONDS,
            ExtensionAnnouncer().tick,
            logger=logger,
            what="Time limit extension notices",
        ),
        name="time-limit-extensions",
    )
