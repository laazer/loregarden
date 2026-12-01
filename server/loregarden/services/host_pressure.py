"""Whether the host was out of room when a held command ended.

A suite SIGKILLed by the kernel's memory killer, or failing on timeouts with
every core oversubscribed, exits non-zero exactly as a real failure does. On
this box a red under memory pressure has repeatedly been the machine, not the
code. `capacity run` samples the host as the held command ends, and a red taken
while the host was at its limit is recorded as capacity-killed rather than
counted as evidence about the code.

Two readings, each optional: free memory as a percentage (macOS
`kern.memorystatus_level`, Linux `MemAvailable / MemTotal`) and the one-minute
load average per cpu. A reading that cannot be taken is None, and its error is
kept; nothing is classified from a reading nobody took.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

#: Free memory at or below this is the host at its limit: macOS reports the
#: critical pressure level from about here, and the kernel starts killing.
MEMORY_FLOOR_PCT = 10.0
#: Load per cpu at or above this is the host at its limit for timing: twice as
#: many runnable threads as cores. A busy day on this box runs at 1.5; a suite
#: failing at 1.5 has failed on its own.
LOAD_CEILING_PER_CPU = 2.0

_MEMINFO = Path("/proc/meminfo")


@dataclass(frozen=True)
class HostReading:
    memory_available_pct: float | None
    load_per_cpu: float | None
    error: str = ""

    @property
    def at_limit(self) -> bool:
        memory = self.memory_available_pct
        load = self.load_per_cpu
        return (memory is not None and memory <= MEMORY_FLOOR_PCT) or (
            load is not None and load >= LOAD_CEILING_PER_CPU
        )

    def describe(self) -> str:
        memory = (
            "unread" if self.memory_available_pct is None else f"{self.memory_available_pct:.0f}%"
        )
        load = "unread" if self.load_per_cpu is None else f"{self.load_per_cpu:.2f}"
        return f"memory free {memory}, load {load} per cpu"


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


def sample_host(
    *,
    read_memory: Callable[[], float] = _read_memory,
    read_load: Callable[[], float] = _read_load_per_cpu,
) -> HostReading:
    """Read both; a reading that fails is None, and says why in `error`."""
    errors: list[str] = []
    memory: float | None = None
    load: float | None = None
    try:
        memory = read_memory()
    except (OSError, ValueError, KeyError, ZeroDivisionError, subprocess.SubprocessError) as exc:
        errors.append(f"memory: {exc}")
    try:
        load = read_load()
    except OSError as exc:
        errors.append(f"load: {exc}")
    return HostReading(memory_available_pct=memory, load_per_cpu=load, error="; ".join(errors))
