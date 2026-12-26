"""Holding new work back while the server reloads, and only then.

`follow_main` reloads at the first tick where a restart would cut nothing short
(`reload_survivors`). Until then nothing is held: agents outlive a reload, so work
started while a change waits does not put that moment off.

It used to be. A restart killed running agents, so a landed change that had waited
10 minutes stopped every lane and every driven ticket for up to 45 while the
slowest agent finished. Once agents survived, that hold only idled the machine: in
the five days to 2026-12-23, 27 stretches of work would have kept a landing waiting
long enough to start it.

New work is held for two things:

- **the reload itself** (`hold_through_reload`): an agent still being started when
  the process goes is one no later server can adopt;
- **the drain**, the bound on the wait. Some traffic never leaves a moment with
  nothing to cut short: on 2026-12-15 Drive chat turns kept the server 14 hours
  behind main, past fixes the Drive thread needed. So past
  `follow_main_drain_after_seconds` new work is held whatever is running, and
  `follow_main_drain_seconds` later the reload goes ahead regardless. The next
  boot's interruption sweep (`fail_interrupted_*`, `resume_interrupted_orchestrations`,
  `resume_chat_waits`) settles what it cuts short, as on every restart.

While work is held, no lane starts an entry (`QueueLaneService.start_lane_head`),
and a ticket being driven stops at its next stage boundary and goes back to the
front of its lane (`reload_yield`). It is not `drain`, which refuses a person's chat
turn too, because the process is going away.

Process-wide and in memory: a reload is what ends it, and a new process has
nothing to hold for. Every reader checks the deadline, so a tick that never comes
back cannot leave the lanes held.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from loregarden.config import settings

logger = logging.getLogger(__name__)

#: What a lane entry held back records, so the board says why it did not start.
RELOAD_HOLD_REASON = (
    "Waiting: the server is about to reload onto a landed change. This entry stays queued."
)


@dataclass(frozen=True)
class HoldTick:
    holding: bool
    #: What this tick did, for the follow-main status; "" when there is nothing to add.
    detail: str = ""
    #: The drain's window has closed: reload now, cutting short what still runs.
    reload_now: bool = False


@dataclass(frozen=True)
class HoldView:
    """The hold as a page shows it. Seconds from now; None when there is no such moment."""

    holding: bool
    drain_starts_in: float | None = None
    drain_ends_in: float | None = None


@dataclass
class _Hold:
    #: When a landed change first had to wait, or None when nothing waits. Nothing
    #: that runs meanwhile restarts it: it is what the drain is measured from.
    behind_since: float | None = None
    #: When the hold ends, or None when there is none.
    until: float | None = None
    #: When the drain's window closes, or None when it has not begun.
    drain_ends: float | None = None
    #: Tickets stepping out of their lane right now (see `yielding`).
    yields: int = 0


_hold = _Hold()
_lock = threading.Lock()


def _now() -> float:
    return time.monotonic()


def _is_holding(now: float) -> bool:
    return _hold.until is not None and now < _hold.until


def note_waiting() -> HoldTick:
    """A tick that wanted to reload and found work a restart would cut short.

    Holds nothing until the wait has lasted `follow_main_drain_after_seconds`, then
    drains: hold, and reload when the window closes.
    """
    after = settings.follow_main_drain_after_seconds
    window = settings.follow_main_drain_seconds
    now = _now()
    with _lock:
        if _hold.behind_since is None:
            _hold.behind_since = now
        behind = now - _hold.behind_since
        if _hold.drain_ends is None:
            if after <= 0 or behind < after:
                return HoldTick(False)
            _hold.drain_ends = _hold.until = now + window
            logger.warning(
                "Reload drain: behind main for %.0f min; no lane starts work and driven tickets "
                "pause at their next stage for at most %.0f min, then the server reloads anyway",
                behind / 60,
                window / 60,
            )
        if now < _hold.drain_ends:
            return HoldTick(
                True,
                f"behind main for {behind / 60:.0f} min, so new work is held whatever is "
                f"running; it reloads in at most {(_hold.drain_ends - now) / 60:.0f} more min, "
                "cutting short what is still running",
            )
        # Hold through the reload; if no tick ever comes back, the lanes still free
        # themselves one window later.
        _hold.until = now + window
        return HoldTick(
            True,
            f"behind main for {behind / 60:.0f} min and drained for {window / 60:.0f} min; "
            "reloading with work still in flight",
            reload_now=True,
        )


def hold_through_reload() -> None:
    """A reload is being asked for: start nothing in the seconds before the process goes.

    An agent already running outlives the reload; one still being started does not.
    A hold already on is kept. `follow_main` ends this one on the tick that finds
    the supervisor refused the build.
    """
    with _lock:
        now = _now()
        if not _is_holding(now):
            _hold.until = now + settings.follow_main_drain_seconds


def note_settled() -> None:
    """Nothing is waiting to reload any more. A cooldown still running keeps running."""
    with _lock:
        if _hold.until is not None:
            logger.warning("Reload hold: ended; nothing is waiting to reload")
        _hold.until = None
        _hold.behind_since = None
        _hold.drain_ends = None


def reset() -> None:
    """Forget everything, for a process that boots more than one app (tests)."""
    with _lock:
        _hold.until = None
        _hold.yields = 0
        _hold.behind_since = None
        _hold.drain_ends = None


def holds_starts() -> bool:
    """Must a lane leave its next entry queued?"""
    with _lock:
        return _hold.yields > 0 or _is_holding(_now())


def view() -> HoldView:
    """Whether new work is held, and when the drain begins or its window closes."""
    after = settings.follow_main_drain_after_seconds
    with _lock:
        now = _now()
        starts_in = ends_in = None
        if _hold.drain_ends is not None:
            ends_in = max(0.0, _hold.drain_ends - now)
        elif _hold.behind_since is not None and after > 0:
            starts_in = max(0.0, _hold.behind_since + after - now)
        return HoldView(_is_holding(now), starts_in, ends_in)


@contextmanager
def yielding(*, required: bool = False) -> Iterator[bool]:
    """Whether a driven ticket must stop here, holding the lanes until it has.

    The entry that continues a ticket is queued before its run ends, so a crash
    between the two loses nothing. A lane that started that entry in the gap
    would adopt the run about to end, and the ticket with it. The hold may expire
    inside the gap, so the lanes stay held for as long as this is open.

    `required` stops the ticket whether or not the hold is still on: its child
    stopped for one.
    """
    with _lock:
        stops = required or _is_holding(_now())
        if stops:
            _hold.yields += 1
    try:
        yield stops
    finally:
        if stops:
            with _lock:
                _hold.yields -= 1
