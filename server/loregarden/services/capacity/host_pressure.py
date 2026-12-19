"""Whether the host was out of room when a held command ended.

A suite SIGKILLed by the kernel's memory killer, or failing on timeouts with
every core oversubscribed, exits non-zero exactly as a real failure does. On
this box a red under memory pressure has repeatedly been the machine, not the
code. `capacity run` samples the host as the held command ends, and a red taken
while the host was at its limit is recorded as capacity-killed rather than
counted as evidence about the code.

Three readings, each optional: free memory as a percentage (macOS
`kern.memorystatus_level`, Linux `MemAvailable / MemTotal`), the one-minute
load average per cpu, and the fraction of cpu time busy
(`host_capacity.read_busy_fraction`). A reading that cannot be taken is None,
and its error is kept; nothing is classified from a reading nobody took.

**Oversubscribed needs both cpu readings.** The load average is the only one
that can say demand is twice the cores (utilisation stops at 100%), but on
macOS it also counts threads blocked on I/O: on 2026-12-02 it read 12.95 on 10
cores while the machine was 62% idle. A red at that moment would have been
excused as the machine's fault. So timing is at its limit only when the load
per cpu is at `LOAD_CEILING_PER_CPU` *and* the cores really are busy
(`CPU_SATURATED_FRACTION`); an unread utilisation excuses nothing.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from loregarden.services.capacity.host_capacity import read_busy_fraction

logger = logging.getLogger(__name__)

#: Free memory at or below this is the host at its limit: macOS reports the
#: critical pressure level from about here, and the kernel starts killing.
MEMORY_FLOOR_PCT = 10.0
#: Load per cpu at or above this is the host at its limit for timing: twice as
#: many runnable threads as cores. A busy day on this box runs at 1.5; a suite
#: failing at 1.5 has failed on its own.
LOAD_CEILING_PER_CPU = 2.0
#: ...and only while this much of all cores' time is busy: a high load average
#: over idle cores is threads waiting on the disk, not a machine out of cpu.
CPU_SATURATED_FRACTION = 0.9

_MEMINFO = Path("/proc/meminfo")


@dataclass(frozen=True)
class HostReading:
    memory_available_pct: float | None
    load_per_cpu: float | None
    cpu_busy_fraction: float | None = None
    error: str = ""

    @property
    def at_limit(self) -> bool:
        memory = self.memory_available_pct
        load = self.load_per_cpu
        busy = self.cpu_busy_fraction
        out_of_memory = memory is not None and memory <= MEMORY_FLOOR_PCT
        oversubscribed = (
            load is not None
            and load >= LOAD_CEILING_PER_CPU
            and busy is not None
            and busy >= CPU_SATURATED_FRACTION
        )
        return out_of_memory or oversubscribed

    def describe(self) -> str:
        memory = (
            "unread" if self.memory_available_pct is None else f"{self.memory_available_pct:.0f}%"
        )
        load = "unread" if self.load_per_cpu is None else f"{self.load_per_cpu:.2f}"
        busy = "unread" if self.cpu_busy_fraction is None else f"{self.cpu_busy_fraction:.0%}"
        return f"memory free {memory}, load {load} per cpu, cpu {busy} busy"


def _memory_from_sysctl() -> float:
    out = subprocess.run(  # noqa: S603 — fixed argv
        ["/usr/sbin/sysctl", "-n", "kern.memorystatus_level"],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    return float(out.stdout.strip())


def _memory_from_meminfo() -> float:
    fields: dict[str, int] = {}
    for line in _MEMINFO.read_text().splitlines():
        name, _, rest = line.partition(":")
        if name in ("MemTotal", "MemAvailable"):
            fields[name] = int(rest.split()[0])
    return 100.0 * fields["MemAvailable"] / fields["MemTotal"]


def _read_memory() -> float:
    return _memory_from_sysctl() if sys.platform == "darwin" else _memory_from_meminfo()


def _read_load_per_cpu() -> float:
    cpus = os.cpu_count()
    if not cpus:
        raise OSError("os.cpu_count() could not determine the cpu count")
    return os.getloadavg()[0] / cpus


def load_per_cpu() -> float:
    """The run queue per core, or 1.0 (an idle machine) when it cannot be read.

    For callers that stretch a timeout by how busy the host is. Fails open: a
    reading nobody can take must not be the reason a budget collapses to its
    unscaled value, so it warns and answers 1.0.
    """
    try:
        return _read_load_per_cpu()
    except OSError as exc:
        logger.warning("could not read the load average (%s); treating the host as idle", exc)
        return 1.0


def sample_host(
    *,
    read_memory: Callable[[], float] = _read_memory,
    read_load: Callable[[], float] = _read_load_per_cpu,
    read_busy: Callable[[], float] = read_busy_fraction,
    measure_cpu: bool = True,
) -> HostReading:
    """Read all three; a reading that fails is None, and says why in `error`.

    `measure_cpu=False` skips the utilisation reading, which can take about a
    second on a fresh process (`host_capacity._MIN_SAMPLE_TICKS`): a command
    that passed is a pass whatever the machine was doing, so nothing waits on it.
    """
    errors: list[str] = []
    memory: float | None = None
    load: float | None = None
    busy: float | None = None
    try:
        memory = read_memory()
    except (OSError, ValueError, KeyError, ZeroDivisionError, subprocess.SubprocessError) as exc:
        errors.append(f"memory: {exc}")
    try:
        load = read_load()
    except OSError as exc:
        errors.append(f"load: {exc}")
    if measure_cpu:
        try:
            busy = read_busy()
        except OSError as exc:
            errors.append(f"cpu busy: {exc}")
    return HostReading(
        memory_available_pct=memory,
        load_per_cpu=load,
        cpu_busy_fraction=busy,
        error="; ".join(errors),
    )
