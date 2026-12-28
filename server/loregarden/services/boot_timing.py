"""How long each step of a server boot took, said only when the boot was slow.

A reload on 2026-12-09 took 182s to answer `/health` against the dev
supervisor's 180s deadline, where boots then took 30-60s, and nothing
recorded which step the time went to. A boot past `SLOW_BOOT_SECONDS` now logs
one warning naming its slowest steps, so the next slow one says where it went.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

#: Boots this long or longer are reported. Low enough to say so when sweeps creep
#: back onto the boot path: at 60s, a usual boot of 54s was never reported.
SLOW_BOOT_SECONDS = 30.0
#: How many of the slowest steps the warning names.
NAMED_STEPS = 5


@dataclass
class BootTimer:
    started: float = field(default_factory=lambda: time.monotonic())
    steps: list[tuple[str, float]] = field(default_factory=list)

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        began = time.monotonic()
        try:
            yield
        finally:
            self.steps.append((name, time.monotonic() - began))

    def report(self, logger: logging.Logger) -> float:
        """Warn when the boot so far was slow; return how long it took."""
        total = time.monotonic() - self.started
        if total >= SLOW_BOOT_SECONDS:
            slowest = sorted(self.steps, key=lambda item: item[1], reverse=True)[:NAMED_STEPS]
            logger.warning(
                "Slow boot: %.0fs before serving. Slowest steps: %s",
                total,
                ", ".join(f"{name} {seconds:.0f}s" for name, seconds in slowest),
            )
        return total
