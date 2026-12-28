"""A thread that renews something on a fixed beat while a `with` block runs.

`capacity run`'s heartbeat and the orchestration keep-alive each started a
daemon thread on entry, woke it every `interval` seconds, and on exit stopped it
and waited a bounded time for it. They differ only in what one beat does, so
that is the one method a subclass writes.

Its own module, importing nothing of loregarden's, because `capacity_line` is
kept free of `capacity_run`'s import graph (see its docstring) and both need it.
"""

from __future__ import annotations

import threading
from typing import Self


class PeriodicRenewal:
    """Call `_beat` every `interval` seconds on a daemon thread until the block exits.

    The join on exit is bounded at one interval plus five seconds, so a beat
    stuck on a locked database cannot hang the work it was vouching for.
    """

    def __init__(self, *, interval: float, name: str) -> None:
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=self._interval + 5)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            if not self._beat():
                return

    def _beat(self) -> bool:
        """One renewal. Return False to stop beating: what it renews is gone."""
        raise NotImplementedError
