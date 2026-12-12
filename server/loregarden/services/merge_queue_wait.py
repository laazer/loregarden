"""Wait for a merge-queue entry to finish, so a caller does not hand-roll a polling loop.

Agents waiting on a landing each wrote a shell loop around
`loregarden_merge_queue_status`, one per wait, and each loop had the same blind
spot: the queue runs inside the main server, and a loop polling the database
cannot tell "still testing" from "nothing is moving it". A server that died
mid-wait would have held the loop for its full four hours.

`wait_for_entry` reads the entry until it reaches a terminal state, reports each
change of state or detail as it happens, and probes the server so a dead queue
ends the wait with that reason instead of a timeout.

A probe that times out is not a dead server. On 2026-12-11 a wait reported "not
answering /health" twice while the server, on a machine swapping hard, kept
running the queue and landed the entry minutes later: a slow answer and a
refused connection had one message, and recovery had none. The probe now says
which (`ServerHealth`), each change is reported, recovery included, and only a
server that is down counts toward giving up.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from loregarden.models.domain import MergeQueueState
from loregarden.models.domain.merge_queue_enums import MERGE_QUEUE_TERMINAL_STATES
from loregarden.services.merge_queue_requests import EntryDetail


class EntryDidNotMerge(RuntimeError):
    """The entry finished without merging: failed, timed out or withdrawn."""

    def __init__(self, entry: EntryDetail) -> None:
        super().__init__(f"{entry.state.value} | {entry.detail}")
        self.entry = entry


class ServerHealth(StrEnum):
    """What one /health probe of the queue's server found."""

    #: It answered in time.
    UP = "up"
    #: It accepted the connection but did not answer in time: alive and busy,
    #: and the queue, which runs inside it, may well still be moving.
    SLOW = "slow"
    #: It refused the connection or answered with a failure: nothing moves the queue.
    DOWN = "down"


@dataclass(frozen=True)
class HealthProbe:
    health: ServerHealth
    #: What the probe saw, for the report: the timeout, or why the connection failed.
    reason: str = ""


class WaitStopped(RuntimeError):
    """The wait ended with no verdict: the deadline passed or the queue's server is gone."""


@dataclass(frozen=True)
class WaitPolicy:
    poll_seconds: float = 30.0
    #: Give up after this long with the entry still live.
    timeout_seconds: float = 5 * 3600.0
    #: Stop once the server has not answered for this long: nothing moves the queue.
    unreachable_seconds: float = 600.0


def wait_for_entry(
    read: Callable[[], EntryDetail],
    probe_server: Callable[[], HealthProbe],
    report: Callable[[str], None],
    policy: WaitPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> EntryDetail:
    """Return the merged entry; raise `EntryDidNotMerge` or `WaitStopped` otherwise."""
    started = clock()
    unreachable_since: float | None = None
    health = _HealthReport(report)
    last_seen: tuple[MergeQueueState, str, str] | None = None
    while True:
        entry = read()
        seen = (entry.state, entry.wait, entry.detail)
        if seen != last_seen:
            report(f"{entry.state.value} | {entry.detail}")
            last_seen = seen
        if entry.state is MergeQueueState.MERGED:
            return entry
        if entry.state in MERGE_QUEUE_TERMINAL_STATES:
            raise EntryDidNotMerge(entry)

        now = clock()
        probe = probe_server()
        health.note(probe, now)
        if probe.health is not ServerHealth.DOWN:
            unreachable_since = None
        elif unreachable_since is None:
            unreachable_since = now
        elif now - unreachable_since >= policy.unreachable_seconds:
            minutes = policy.unreachable_seconds / 60
            raise WaitStopped(
                f"the server that runs the merge queue has been down for "
                f"{minutes:.0f} min ({probe.reason}), so nothing can move entry {entry.id} "
                f"(still {entry.state.value}); start it with `task server`, then wait again"
            )
        if now - started >= policy.timeout_seconds:
            hours = policy.timeout_seconds / 3600
            raise WaitStopped(
                f"entry {entry.id} is still {entry.state.value} after {hours:.1f} h: {entry.detail}"
            )
        sleep(policy.poll_seconds)


class _HealthReport:
    """Reports the server's health when it changes, and how long a bad spell lasted."""

    def __init__(self, report: Callable[[str], None]) -> None:
        self._report = report
        self._health = ServerHealth.UP
        self._since = 0.0

    def note(self, probe: HealthProbe, now: float) -> None:
        if probe.health is self._health:
            return
        if probe.health is ServerHealth.UP:
            self._report(
                f"the server that runs the merge queue answers /health again, after "
                f"{_duration(now - self._since)}"
            )
        elif probe.health is ServerHealth.SLOW:
            self._report(
                f"the server that runs the merge queue is slow: {probe.reason}; it is up, "
                "so the queue may still be moving"
            )
        else:
            self._report(f"the server that runs the merge queue is down: {probe.reason}")
        if self._health is ServerHealth.UP or probe.health is ServerHealth.UP:
            self._since = now
        self._health = probe.health


def _duration(seconds: float) -> str:
    return f"{seconds / 60:.0f} min" if seconds >= 90 else f"{seconds:.0f} s"
