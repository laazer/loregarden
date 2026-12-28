"""Is the server about to restart onto a landed change, and is new work paused for it?

Tickets that stop starting look the same whether the queue is broken or the
server is about to update, and only a log said which: on 2026-12-23 the operator
asked twice why nothing was running, both times during a reload hold. The top bar
shows this on every page.

What landed and what it waits for comes from `follow_main`'s last tick, up to one
tick old. Whether new work is held comes from this process (`reload_hold`), because
that is what the lanes ask.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from loregarden.models.domain import FollowMainState, ServerUpdatePhase
from loregarden.services import reload_hold
from loregarden.services.follow_main import running_build
from loregarden.services.follow_main_status import (
    WAITING_STATES,
    FollowStatus,
    read_follow_status,
)
from pydantic import BaseModel


class WaitingOn(BaseModel):
    """Work the restart would cut short: a ticket, or chat turns (no ticket)."""

    ticket_id: str
    external_id: str
    doing: str


class ServerUpdate(BaseModel):
    phase: ServerUpdatePhase
    waiting_since: str = ""
    #: When new work stops starting if nothing changes; "" when unknown. This and
    #: `restarts_by` are acted on by the next tick, so up to one tick late.
    pauses_at: str = ""
    #: When the server restarts whatever is running, once the drain began; "" when unknown.
    restarts_by: str = ""
    waiting_on: list[WaitingOn] = []
    #: Why the last tick could not be read. The doctor and Machine → Versions report it too.
    error: str = ""


def _phase(status: FollowStatus | None, *, holding: bool) -> ServerUpdatePhase:
    if status is None:
        return ServerUpdatePhase.PAUSED if holding else ServerUpdatePhase.NONE
    if status.state is FollowMainState.RELOADING:
        # Not holding means a later tick found the supervisor refused the build
        # (`follow_main._settle_hold`): nothing is restarting, and the doctor says why.
        return ServerUpdatePhase.RESTARTING if holding else ServerUpdatePhase.NONE
    if holding:
        return ServerUpdatePhase.PAUSED
    return ServerUpdatePhase.WAITING if status.state in WAITING_STATES else ServerUpdatePhase.NONE


def _this_boots(status: FollowStatus | None) -> FollowStatus | None:
    """``status``, unless the process before this one wrote it.

    A restart leaves "reloading" in the file until the new process's first tick,
    minutes after the update is over.
    """
    _head, booted_at = running_build()
    if status is None or booted_at is None or not status.at:
        return status
    # `at` is whole seconds, so a tick in the boot's own second still counts.
    return status if _parsed(status.at) >= booted_at.replace(microsecond=0) else None


def _parsed(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def _at(seconds_from_now: float | None) -> str:
    if seconds_from_now is None:
        return ""
    moment = datetime.now(timezone.utc) + timedelta(seconds=seconds_from_now)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def server_update(repo_root: Path) -> ServerUpdate:
    """Where the update is, what it waits for, and by when it pauses work or restarts."""
    hold = reload_hold.view()
    error = ""
    status = None
    try:
        status = _this_boots(read_follow_status(repo_root))
    except ValueError as exc:
        error = str(exc)
    phase = _phase(status, holding=hold.holding)
    if status is None or phase is ServerUpdatePhase.NONE:
        return ServerUpdate(phase=phase, restarts_by=_at(hold.drain_ends_in), error=error)
    return ServerUpdate(
        phase=phase,
        waiting_since=status.waiting_since,
        pauses_at=_at(hold.drain_starts_in) if phase is ServerUpdatePhase.WAITING else "",
        restarts_by=_at(hold.drain_ends_in),
        waiting_on=[WaitingOn(**line) for line in status.waiting_on],
    )
