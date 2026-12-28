"""The clock behind the reconciliation pass.

Separate from `reconciliation` so the pass itself stays a plain synchronous
function anything can call — a test, a CLI, the startup lifespan — with no
asyncio in its way. This module owns only the cadence.

Two things it must never do: block the event loop, and die. The sweeps are
synchronous SQLite, so they run on a worker thread; and every iteration is
wrapped, because a loop that exits on the first bad row silently returns the
system to the cadence this ticket removed — repair only when someone restarts.
"""

from __future__ import annotations

import asyncio
import logging

from loregarden.config import settings
from loregarden.core.periodic import run_every
from loregarden.db.session import engine
from loregarden.services.reconciliation import reconcile_once
from sqlmodel import Session

logger = logging.getLogger(__name__)


def _sweep() -> None:
    """One pass, in its own session, on a worker thread.

    A pass that ran but had steps fail is logged here, at warning: the pass
    itself never raises (`reconcile_once` records each step's failure and moves
    on), so `run_every`'s exception guard would never see it.
    """
    with Session(engine) as session:
        failed = reconcile_once(session)
    if failed:
        logger.warning("Reconciliation pass completed with failures: %s", ", ".join(failed))


def start_reconcile_loop(interval_seconds: float | None = None) -> asyncio.Task | None:
    """Start the loop, or return None when the interval disables it.

    A non-positive interval is the off switch, for a test process. Boot runs only
    the steps marked `at_startup`, so with the timer off the rest never run; a
    server started that way says so.
    """
    if interval_seconds is None:
        interval_seconds = settings.reconcile_interval_seconds
    if interval_seconds <= 0:
        logger.warning(
            "Reconciliation timer disabled (interval=%s): only the boot sweeps run, and "
            "every other repair is off",
            interval_seconds,
        )
        return None
    logger.info("Reconciliation timer running every %.0fs", interval_seconds)
    return asyncio.create_task(
        run_every(interval_seconds, _sweep, logger=logger, what="Reconciliation loop iteration")
    )
