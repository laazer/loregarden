"""The server's background timers: one blocking pass, repeated on a worker thread.

Every timer the server starts (the CI poll, the merge-queue fast tick, the
reconcile pass, autopilot, the reference-survey feeder, …) used to carry its own
copy of this loop. The copies agreed on the rules, and the rules are the reason
there is one place to read them now:

- **Sleep first.** Startup has just settled what could not wait, so the first pass
  leaves the server its first seconds to answer the requests a reload held up.
- **The pass runs on a worker thread.** Every pass does blocking SQLite and
  subprocess work; run on the event loop, one slow pass would stall every
  request the server is serving.
- **A failing pass is logged and the timer carries on.** One bad tick must not
  silently end a timer the server relies on for the rest of its life, so the
  failure goes to ``logger.exception`` under the caller's own logger, and the
  next tick tries again.
- **Cancellation ends it.** Shutdown cancels the task; ``CancelledError`` is
  re-raised rather than caught by the guard above, which would loop forever.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable


def _always() -> bool:
    return True


async def run_every(
    interval_seconds: float,
    tick: Callable[[], object],
    *,
    logger: logging.Logger,
    what: str,
    keep_going: Callable[[], bool] = _always,
) -> None:
    """Call `tick` on a worker thread every `interval_seconds` until cancelled.

    `what` names the pass in the failure line ("CI poll tick"). `keep_going` is
    checked before each sleep; a timer that can switch itself off (the idle
    instance sweep) returns False to end the loop cleanly.
    """
    while keep_going():
        try:
            await asyncio.sleep(interval_seconds)
            await asyncio.to_thread(tick)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the timer outliving a bad pass is the point; logged
            logger.exception("%s failed; continuing", what)
