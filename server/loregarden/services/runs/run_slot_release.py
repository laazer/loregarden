"""Give back the execution slot a finished run held.

Split out of `run_completion`, whose module was at its size cap; `complete_run`
calls this from its `finally`.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from loregarden.models.domain import AgentRun

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService

logger = logging.getLogger(__name__)


def release_execution_slot(orch: OrchestrationService, run: AgentRun) -> None:
    """Give back the queue slot this run held, if it held one.

    Called from `complete_run`'s `finally` rather than from the tail above,
    because everything in that tail is best-effort and any of it can raise: a
    ticket that will not load returns early, an artifact refresh that fails
    unwinds the rest. Releasing last *inside* the tail meant each of those
    leaked a slot — the board then showed the lane running a run that had
    finished, which is where a lane reading "succeeded" comes from.

    Hooked at completion because this is the one place every run reaches its
    terminal status, whatever started it. `ParallelRunService` once had an
    `on_parallel_run_complete` written to do this with no callers at all, so a
    run started from the queue claimed a slot and never gave it back — the
    board lost a lane per launch until nothing could start. (That method, and
    the publish half stranded with it, are gone: landing now happens at the
    ticket's terminal stage — see `landing.py`.)

    Best-effort: a run's completion is already durable by the time we get here,
    and failing to release a slot must not undo it. The slot is recoverable
    (it releases on the next completion, or by hand); a lost completion is not.
    """
    from loregarden.services.parallel_queue import ParallelQueueService

    try:
        ParallelQueueService(orch.session).on_run_complete_sync(run.id)
    except Exception:  # noqa: BLE001 - best-effort slot release; a lost completion is worse
        logger.warning("Failed to release the execution slot for run %s", run.id, exc_info=True)
