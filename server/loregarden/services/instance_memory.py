"""Killing a launched instance that is eating the machine's memory.

Launched instances reserve nothing in the capacity ledger and had no ceiling, so on
2026-12-30 one preview server grew to 56 GB on a 64 GB Mac and took the machine's
memory with it. This watches each one's whole process tree (`uv` plus the server
it runs, `npm` plus Vite) and kills the tree once it is over the limit.

It differs from the idle sweep (`instance_idle`) in two ways, both on purpose:

- **A live owning run is no veto.** That server belonged to a running stage.
- **It does not ask first.** SIGTERM lets a runaway keep growing through the grace
  period, and a branch instance holds only a disposable database. The tree is
  frozen and killed (`kill_tree`).

The record stays, exited, with the reason in ``last_error``, which the instances
list and `loregarden_instance_status` already show.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from lore_eden.instances import InstanceManager, InstanceRecord, InstanceRole, InstanceState
from loregarden.config import settings
from loregarden.core.memory_footprint import can_measure, footprint_bytes
from loregarden.core.periodic import run_every
from loregarden.core.process_tree import descendants, kill_tree, read_parents
from loregarden.services.local_instances import get_instance_manager

logger = logging.getLogger(__name__)

_BYTES_PER_MB = 1024 * 1024
#: How long a killed tree has to disappear before the record says it did not.
_EXIT_WAIT_SECONDS = 10.0
_EXIT_POLL_SECONDS = 0.1


@dataclass(frozen=True)
class MemoryStop:
    """One instance over the limit, and whether killing it worked."""

    id: str
    footprint_mb: float
    stopped: bool


def tree_footprint_mb(root: int, parents: dict[int, int]) -> float:
    """Physical memory held by ``root`` and everything below it, in MB."""
    pids = {root} | descendants(root, parents)
    return sum(footprint_bytes(pid) for pid in pids) / _BYTES_PER_MB


def _watched(manager: InstanceManager) -> list[InstanceRecord]:
    """Live instances this server's templates launched: never a main, or another host's."""
    ours = {template.name for template in manager.templates.describe_all()}
    return [
        record
        for record in manager.registry.scan().records
        if record.managed
        and record.role == InstanceRole.BRANCH
        and record.template in ours
        and manager.registry.is_alive(record)
    ]


def stop_over_limit(manager: InstanceManager, *, limit_mb: float) -> list[MemoryStop]:
    """Kill every watched instance whose process tree holds more than ``limit_mb``."""
    watched = _watched(manager)
    if not watched:
        return []
    parents = read_parents()
    stops: list[MemoryStop] = []
    for record in watched:
        try:
            used = tree_footprint_mb(record.pid, parents)
        except OSError as exc:
            logger.warning("could not measure the memory of instance %s: %s", record.id, exc)
            continue
        if used > limit_mb:
            stops.append(_stop(manager, record, used=used, limit_mb=limit_mb))
    return stops


def _stop(
    manager: InstanceManager, record: InstanceRecord, *, used: float, limit_mb: float
) -> MemoryStop:
    reason = (
        f"stopped for using {used / 1024:.1f} GB of memory, over the "
        f"{limit_mb / 1024:.1f} GB limit for a launched instance "
        "(LOREGARDEN_INSTANCE_MEMORY_LIMIT_MB). Restarting it runs the same code."
    )
    # Written before the kill: whoever reads the instance first after it exits
    # records "exited with code -9" unless a reason is already there.
    _explain(manager, record, reason)
    failure = ""
    try:
        kill_tree(record.pid)
    except OSError as exc:
        failure = str(exc)
    if not failure and not _exited(manager, record):
        failure = f"still running {_EXIT_WAIT_SECONDS:.0f}s after SIGKILL"
    if failure:
        reason = (
            f"using {used / 1024:.1f} GB of memory, over the {limit_mb / 1024:.1f} GB limit, "
            f"and could not be stopped: {failure}"
        )
    # And again after it: a read that found it still starting clears the reason.
    _explain(manager, record, reason)
    logger.warning("Instance %s (%s, pid %s) %s", record.id, record.name, record.pid, reason)
    return MemoryStop(record.id, used, stopped=not failure)


def _explain(manager: InstanceManager, record: InstanceRecord, reason: str) -> None:
    with manager.registry.lock():
        current = manager.registry.get(record.id)
        # Dismissed or restarted meanwhile: the reason is about a process that is gone.
        if current is not None and current.pid == record.pid:
            manager.registry.put(current.model_copy(update={"last_error": reason}))


def _exited(manager: InstanceManager, record: InstanceRecord) -> bool:
    """Wait for the kill to show. Refreshing is also what reaps our own child."""
    deadline = time.monotonic() + _EXIT_WAIT_SECONDS
    while True:
        current = manager.registry.get(record.id)
        if current is None or current.pid != record.pid:
            return True
        if manager.refresh(current).state == InstanceState.EXITED:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_EXIT_POLL_SECONDS)


def _tick() -> None:
    stop_over_limit(get_instance_manager(), limit_mb=settings.instance_memory_limit_mb)


def start_instance_memory_loop() -> asyncio.Task | None:
    """Start the watch, or None when a setting or the platform turns it off."""
    if settings.instance_memory_limit_mb <= 0 or settings.instance_memory_check_seconds <= 0:
        return None
    if not can_measure():
        logger.warning(
            "Launched instances have no memory limit: this platform reports no footprint"
        )
        return None
    return asyncio.create_task(
        run_every(
            settings.instance_memory_check_seconds,
            _tick,
            logger=logger,
            what="Instance memory watch",
        ),
        name="instance-memory-watch",
    )
