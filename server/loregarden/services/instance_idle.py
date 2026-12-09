"""Stopping launched instances nobody is using.

A branch server or client launched for a review runs until someone stops it,
and a run that ended without stopping what it launched leaves a whole control
plane or Vite client resident: 12 of the 109 runs that launched instances, by
the call log on 2026-11-28. The mechanism is lore-eden's
(`InstanceManager.stop_idle`): it stops managed branch instances unused past a
window and keeps their records, exited, with the reason, so `list_instances`
says what happened. This module supplies loregarden's part, which is
deciding what is still in use and running the sweep on a clock.

**What counts as in use.** Any read of the instance through the manager (the
library records it) and, here, the run that launched it: an instance whose
owning run, or that run's orchestration, is still live is never stopped,
however long it sits. An owner this database does not know (a run id from
another host sharing the registry, or none at all) gets no veto, except that
an instance launched from a template this server does not have is not ours to
judge and is always kept.

**Turning itself off.** When the library reports a host that cannot signal a
process group, or any instance it could not stop, the sweep disables itself
for the life of the process and says why at warning. It does not retry an
instance it could not stop every minute, and it never leaves one half-stopped.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from lore_eden.instances import InstanceManager, InstanceRecord
from lore_eden.instances.models import IdleSweep
from loregarden.config import settings
from loregarden.db import session as db_session
from loregarden.models.domain import AgentRun, OrchestrationRun
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.local_instances import get_instance_manager
from loregarden.services.parallel_queue import LIVE_ORCHESTRATION_STATUSES
from sqlmodel import Session

logger = logging.getLogger(__name__)


@dataclass
class SweepState:
    """Why the sweep stopped running, once it has; empty while it runs."""

    disabled_reason: str = ""


_STATE = SweepState()


def sweep_state() -> SweepState:
    return _STATE


def keep_in_use(session: Session, manager: InstanceManager) -> Callable[[InstanceRecord], bool]:
    """The veto `stop_idle` asks about an instance already past the idle window."""

    ours = {template.name for template in manager.templates.describe_all()}

    def keep(record: InstanceRecord) -> bool:
        if record.template not in ours:
            return True
        return bool(record.owner) and _owner_live(session, record.owner)

    return keep


def _owner_live(session: Session, owner: str) -> bool:
    run = session.get(AgentRun, owner)
    if run is None:
        return False
    if run.status in UNFINISHED_RUN_STATUSES:
        return True
    if not run.orchestration_run_id:
        return False
    orchestration = session.get(OrchestrationRun, run.orchestration_run_id)
    return orchestration is not None and orchestration.status in LIVE_ORCHESTRATION_STATUSES


def sweep_idle_instances(
    manager: InstanceManager,
    *,
    idle: timedelta,
    now: datetime | None = None,
    state: SweepState = _STATE,
) -> IdleSweep | None:
    """One pass. None when the sweep has turned itself off."""
    if state.disabled_reason:
        return None
    # Through the module, at call time: the engine a test swaps in is the one read.
    with Session(db_session.engine) as session:
        sweep = manager.stop_idle(idle=idle, keep=keep_in_use(session, manager), now=now)
    for stop in sweep.stopped:
        logger.warning(
            "Stopped idle instance %s (%s): unused for %ss since %s",
            stop.id,
            stop.name,
            stop.idle_seconds,
            stop.last_active_at.isoformat(),
        )
    _disable_on_failure(sweep, state)
    return sweep


def _disable_on_failure(sweep: IdleSweep, state: SweepState) -> None:
    if sweep.disabled_reason:
        state.disabled_reason = sweep.disabled_reason
    elif sweep.failed:
        failures = "; ".join(f"{failure.id} ({failure.error})" for failure in sweep.failed)
        state.disabled_reason = (
            f"could not stop {failures}; left running, and the idle sweep is off until "
            "the server restarts"
        )
    if state.disabled_reason:
        logger.warning("Idle instance sweep turned itself off: %s", state.disabled_reason)


def _tick() -> None:
    sweep_idle_instances(
        get_instance_manager(), idle=timedelta(minutes=settings.instance_idle_stop_minutes)
    )


async def run_instance_idle_loop(interval_seconds: float) -> None:
    while not _STATE.disabled_reason:
        try:
            await asyncio.sleep(interval_seconds)
            await asyncio.to_thread(_tick)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the loop outliving a bad tick is the point; logged below
            logger.exception("Idle instance sweep failed; trying again next tick")


def start_instance_idle_loop() -> asyncio.Task | None:
    """Start the sweep, or None when either setting turns it off."""
    if settings.instance_idle_stop_minutes <= 0 or settings.instance_idle_sweep_seconds <= 0:
        return None
    return asyncio.create_task(
        run_instance_idle_loop(settings.instance_idle_sweep_seconds), name="instance-idle-sweep"
    )
