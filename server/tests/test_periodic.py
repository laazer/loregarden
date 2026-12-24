"""The rules every background timer shares, pinned once on `run_every`.

Each test drives the loop by events, not by time: the interval is zero, so an
iteration is a bare yield, and the driver resumes on the tick that reaches its
target (the same shape `test_reconcile_timer` arrived at after two wall-clock
races). The guards below bound only a loop that is broken; a correct one never
gets near them.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable

from loregarden.core.periodic import run_every

#: Bounds a loop that has stopped ticking without ending.
_HANG_GUARD_SECONDS = 30.0
#: Bounds how long a cancelled loop may take to end. A correct loop ends at its
#: next await, in microseconds.
_CANCEL_GUARD_SECONDS = 5.0
_LOGGER = logging.getLogger("tests.periodic")


class _Loop:
    """A running `run_every` task, with an escape hatch the test controls.

    The hatch is part of the loop's `keep_going`. A loop that swallows
    cancellation never ends on `cancel()`, and `asyncio.run`'s own cleanup would
    then hang on it too, so a broken loop would hang the suite instead of
    failing it. Tripping the hatch ends even that loop at its next check.
    """

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.calls = 0
        self.escaped = False

    async def cancel(self) -> bool:
        """Cancel the loop; True only if that cancellation is what ended it."""
        assert self.task is not None
        self.task.cancel()
        await asyncio.wait({self.task}, timeout=_CANCEL_GUARD_SECONDS)
        ended_on_cancel = self.task.done() and self.task.cancelled()
        if not self.task.done():
            self.escaped = True
            self.task.cancel()
            await asyncio.wait({self.task}, timeout=_CANCEL_GUARD_SECONDS)
        return ended_on_cancel


async def _drive(
    tick: Callable[[], object], target: int, keep_going: Callable[[], bool] | None = None
) -> _Loop:
    """Run the loop until `tick` has been called `target` times or the loop ends."""
    loop = asyncio.get_running_loop()
    running = _Loop()
    reached = asyncio.Event()

    def counted() -> object:
        running.calls += 1
        if running.calls >= target:
            loop.call_soon_threadsafe(reached.set)
        return tick()

    def keep_going_unless_escaped() -> bool:
        if running.escaped:
            return False
        return keep_going() if keep_going is not None else True

    running.task = asyncio.create_task(
        run_every(
            0, counted, logger=_LOGGER, what="test tick", keep_going=keep_going_unless_escaped
        )
    )
    waiter = asyncio.create_task(reached.wait())
    await asyncio.wait(
        {running.task, waiter}, return_when=asyncio.FIRST_COMPLETED, timeout=_HANG_GUARD_SECONDS
    )
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)
    return running


def test_it_ticks_again_and_again_until_cancelled():
    async def scenario():
        running = await _drive(lambda: None, 3)
        still_running = not running.task.done()
        ended_on_cancel = await running.cancel()
        return running.calls, still_running, ended_on_cancel

    calls, still_running, ended_on_cancel = asyncio.run(scenario())

    assert calls >= 3
    assert still_running, "the loop ended on its own instead of waiting for its next tick"
    assert ended_on_cancel, "cancellation must end the task, not be swallowed by the guard"


def test_a_failing_tick_is_logged_and_the_loop_carries_on(caplog):
    def explode() -> None:
        raise RuntimeError("tick exploded")

    async def scenario():
        running = await _drive(explode, 2)
        still_running = not running.task.done()
        await running.cancel()
        return running.calls, still_running

    with caplog.at_level(logging.ERROR, logger=_LOGGER.name):
        calls, still_running = asyncio.run(scenario())

    assert calls >= 2, "the loop died on the first failing tick"
    assert still_running
    failures = [r for r in caplog.records if r.name == _LOGGER.name]
    assert failures, "a failing tick must be logged under the caller's logger"
    assert all(r.exc_info and r.exc_info[0] is RuntimeError for r in failures)


def test_the_tick_runs_off_the_event_loop_thread():
    async def scenario():
        loop_thread = threading.get_ident()
        seen: list[int] = []
        running = await _drive(lambda: seen.append(threading.get_ident()), 1)
        await running.cancel()
        return loop_thread, seen

    loop_thread, seen = asyncio.run(scenario())

    assert seen and loop_thread not in seen, "a blocking tick on the loop thread stalls requests"


def test_keep_going_false_ends_the_loop_on_its_own():
    switched_off = False

    def tick() -> None:
        nonlocal switched_off
        switched_off = True

    async def scenario():
        running = await _drive(tick, 2, keep_going=lambda: not switched_off)
        await asyncio.wait({running.task}, timeout=_CANCEL_GUARD_SECONDS)
        ended_on_its_own = running.task.done() and not running.task.cancelled()
        if not running.task.done():
            await running.cancel()
        return running.calls, ended_on_its_own

    calls, ended_on_its_own = asyncio.run(scenario())

    assert ended_on_its_own, "the loop kept going after keep_going turned False"
    assert calls == 1, "the loop ticked again after switching itself off"
