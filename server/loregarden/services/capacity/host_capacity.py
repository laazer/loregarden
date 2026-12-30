"""What this machine's own capacity is — the host pool's ceiling.

The docker pool measures the Docker VM through `docker info`; this measures the
machine the VM, the test suites and the agents all run on. No daemon is
involved, so a host claim keeps working while Docker is stopped.

The derivation mirrors `docker_capacity.resolve_ceiling` — override, measured,
stale, unknown — and fails closed the same way: a machine nobody could measure
is not a machine with no limit.

**The ceiling is the machine's size; it is not what is free.** It is static:
`cpu_count * headroom - reserved`, 7 cpus on the 10-core development machine.
The ledger only sees processes that reserve through it, and on 2026-11-09 the
window server, a browser, `fseventsd`, Bluetooth and the dev server's reloader
used about 7 cores between them while a suite held a "heavy" 4 of the 7 — load
average 41-72, 0% idle. `external_cpus` is that missing figure: busy cores
(the fraction of cpu time not idle since the last reading, times the core
count) less what the ledger holds. The drain reads it through
`docker_ledger.load_gate_cpus`.

**Busy cores, not the load average.** This used to read the 1-minute load
average, as make does. On macOS that counts threads blocked on I/O and trails
the machine by a minute, so an idle but I/O-heavy box looks full: on
2026-12-02 a pre-push claim of 2 cpus waited out its full patience (600s) with
`external_cpus` 8.0 from a load average of 12.95 while `top` showed 62% idle,
about 6 free cores. The kernel's cpu tick counters say what the load average
only suggests — how much of each core's time was spent running something —
so the reading is `host_statistics(HOST_CPU_LOAD_INFO)` on darwin and
`/proc/stat` on Linux, both in-process (see `_read_physical_memory` for why
this module does not fork). A tick counter is cumulative, so a reading is the
difference between two snapshots: the previous one this process took, when it
is recent enough to describe now, else one taken now and another once enough
ticks have passed (`_MIN_SAMPLE_TICKS`; about a second on Apple silicon).
Time a core spends waiting on I/O is idle time here (`iowait` on Linux is
counted as idle), which is the point: a core waiting on the disk can run a
test.

It holds a claim back the way GNU make's `-l` does (`mirror/make` `src/job.c` at
`c63a5bc6`, `start_waiting_job`: a job waits on
`job_slots_used > 0 && load_too_high()`).
Two parts of make's rule carry over unchanged: the load counts only while
something is already running, so an empty ledger always admits its head and
the line cannot deadlock on load nobody in it can release; and make subtracts
its own recently started jobs from the load it judges by, which here is
subtracting `held_cpus`. Three parts differ. Make measures load with
`getloadavg`; this measures utilisation, for the reason above. Make fails open
when `getloadavg` fails (it warns and treats load as 0); this module fails
closed, counting the whole ceiling as busy. And make waits indefinitely, while
a claim here is held back for at most `host_load_patience_seconds` of its
wait: an agent's 0.25-cpu lease is always held, so make's "nothing running"
escape would rarely open, and a box that is always busy would otherwise starve
the line. Claims under `host_load_gate_min_cpus` (agent runs, light services)
are never held back: their wait budget is shorter than a busy afternoon.

**Memory in use is measured too, and only shown.** `read_host_memory` is what the
machine is using now, whoever is using it; the ledger knows only what jobs
booked. On 2026-12-30 it held 12 GB of a 47 GB ceiling while the 64 GB machine
was out of memory: one unreserved process had a 56 GB footprint, nearly all of
it compressed or swapped, so even its resident size read 1.4 GB. No claim is
held back by this figure; `HostMemory` says what counts as used.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from loregarden.config import settings
from loregarden.models.domain.enums_capacity import DockerCeilingSource
from loregarden.services.capacity.docker_capacity import Ceiling, failed_probe_ceiling

logger = logging.getLogger(__name__)

_BYTES_PER_MB = 1024 * 1024
#: macOS reads its counters through libc/Mach; everything else through procfs/sysconf.
_ON_DARWIN = sys.platform == "darwin"  # py-org: allow-string - sys.platform is Python's vocabulary

#: Reads physical memory in bytes, raising OSError with the reason when it cannot.
#: Injected so tests hand in a canned size or failure.
MemoryReader = Callable[[], int]

#: Reads the fraction of all cores' time spent busy, in [0, 1], raising OSError
#: when it cannot. Injected for tests.
LoadReader = Callable[[], float]

#: A reading spans at least this many cpu ticks (all cores together), so it is
#: an average over real time rather than one scheduler tick. Linux counts 100
#: per core per second, so 10 cores reach it in 0.1s. Apple silicon publishes
#: its counters in bursts about once a second (measured 2026-12-02: a few
#: ticks every 12ms, then nothing for ~0.95s), so there a fresh reading
#: usually waits for the next burst.
_MIN_SAMPLE_TICKS = 200
#: How long a fresh reading waits for those ticks before failing (closed).
_MAX_SAMPLE_SECONDS = 2.0
_SAMPLE_STEP_SECONDS = 0.05
#: A previous snapshot older than this averages over too long to describe now,
#: so a fresh one is taken instead. The drain re-measures every
#: `host_load_max_age_seconds` (15s) while anyone waits, inside this.
_MAX_DELTA_SECONDS = 60.0


@dataclass(frozen=True)
class CpuTicks:
    """Cumulative cpu time across all cores, in clock ticks, split busy/idle."""

    busy: int
    idle: int


#: Darwin's `natural_t` tick counters are 32-bit and wrap; Linux's do not.
_DARWIN_TICK_MODULUS = 1 << 32
_HOST_CPU_LOAD_INFO = 3  # <mach/host_info.h>
_CPU_STATE_USER, _CPU_STATE_SYSTEM, _CPU_STATE_IDLE, _CPU_STATE_NICE = range(4)
_PROC_STAT = "/proc/stat"


class _DarwinHost:
    """libc's Mach entry points, bound once: `mach_host_self()` hands out a new
    port right on every call, so asking for it per reading would leak them."""

    def __init__(self) -> None:
        self.libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        self.libc.mach_host_self.restype = ctypes.c_uint32
        self.port = self.libc.mach_host_self()


@functools.cache
def _darwin_host() -> _DarwinHost:
    return _DarwinHost()


def _darwin_ticks() -> CpuTicks:
    host = _darwin_host()
    info = (ctypes.c_uint32 * 4)()
    count = ctypes.c_uint32(len(info))
    status = host.libc.host_statistics(host.port, _HOST_CPU_LOAD_INFO, info, ctypes.byref(count))
    if status != 0:
        raise OSError(f"host_statistics(HOST_CPU_LOAD_INFO) returned kern_return_t {status}")
    busy = info[_CPU_STATE_USER] + info[_CPU_STATE_SYSTEM] + info[_CPU_STATE_NICE]
    return CpuTicks(busy=busy, idle=info[_CPU_STATE_IDLE])


def _proc_stat_ticks(text: str) -> CpuTicks:
    """The aggregate `cpu` line of `/proc/stat`: user nice system idle iowait
    irq softirq steal [guest guest_nice]. Guest time is already inside user and
    nice, so it is not added again; iowait is idle (the module docstring says
    why)."""
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[0] == "cpu":
            values = [int(v) for v in fields[1:9]]
            if len(values) < 8:
                values += [0] * (8 - len(values))
            user, nice, system, idle, iowait, irq, softirq, steal = values
            return CpuTicks(busy=user + nice + system + irq + softirq + steal, idle=idle + iowait)
    raise OSError(f"{_PROC_STAT} has no aggregate cpu line")


def _read_cpu_ticks() -> CpuTicks:
    if _ON_DARWIN:
        return _darwin_ticks()
    try:
        with open(_PROC_STAT, encoding="ascii") as handle:
            text = handle.read()
        return _proc_stat_ticks(text)
    except ValueError as exc:
        raise OSError(f"could not parse {_PROC_STAT}: {exc}") from exc


def _ticks_between(before: CpuTicks, after: CpuTicks, modulus: int) -> tuple[int, int]:
    busy = after.busy - before.busy
    idle = after.idle - before.idle
    if modulus:
        busy %= modulus
        idle %= modulus
    return busy, idle


def busy_fraction(before: CpuTicks, after: CpuTicks, *, modulus: int = 0) -> float:
    """The share of cpu time between two snapshots that was busy.

    `modulus` undoes a counter that wrapped (darwin's are 32-bit). Raises
    OSError when no time passed or the counters went backwards, rather than
    answering 0 for "could not tell".
    """
    busy, idle = _ticks_between(before, after, modulus)
    total = busy + idle
    if busy < 0 or idle < 0 or total <= 0:
        raise OSError(f"cpu tick counters did not advance ({before} -> {after})")
    return busy / total


class _BusySampler:
    """The busy fraction since this process's previous reading.

    Holds the last snapshot so a long-lived server judges by the time since it
    last looked (about `host_load_max_age_seconds`) without waiting; a fresh
    process, or one whose last look is stale, reads until `_MIN_SAMPLE_TICKS`
    have passed or `_MAX_SAMPLE_SECONDS` run out.
    """

    def __init__(
        self,
        *,
        read_ticks: Callable[[], CpuTicks],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        modulus: int = 0,
    ) -> None:
        self._read_ticks = read_ticks
        self._clock = clock
        self._sleep = sleep
        self._modulus = modulus
        self._lock = threading.Lock()
        self._last: tuple[float, CpuTicks] | None = None

    def __call__(self) -> float:
        with self._lock:
            started = self._clock()
            last = self._last
            if last is not None and started - last[0] <= _MAX_DELTA_SECONDS:
                before = last[1]
            else:
                before = self._read_ticks()
            after = self._read_ticks()
            while (
                sum(_ticks_between(before, after, self._modulus)) < _MIN_SAMPLE_TICKS
                and self._clock() - started < _MAX_SAMPLE_SECONDS
            ):
                self._sleep(_SAMPLE_STEP_SECONDS)
                after = self._read_ticks()
            self._last = (self._clock(), after)
            return busy_fraction(before, after, modulus=self._modulus)


read_busy_fraction: LoadReader = _BusySampler(
    read_ticks=_read_cpu_ticks,
    modulus=_DARWIN_TICK_MODULUS if _ON_DARWIN else 0,
)


@dataclass(frozen=True)
class ExternalLoad:
    """Busy cores the ledger does not hold, or why they could not be measured.

    A failed read reports the whole ceiling as busy rather than zero: "nobody
    could measure the load" must not read as "the machine is idle".
    """

    cpus: float
    error: str = ""
    #: The one-minute load average per cpu, or 0.0 where it was not read. Not
    #: what holds a claim back (busy cores are, above); how LONG it is held back
    #: (`docker_ledger.load_patience_seconds`), because only the load average
    #: can say demand is more than the cores, where utilisation stops at 100%.
    load_per_cpu: float = 0.0


def external_cpus(
    *,
    ncpu: int,
    ceiling_cpus: float,
    held_cpus: float,
    read_load: LoadReader | None = None,
) -> ExternalLoad:
    """Busy cores less what the ledger holds; see the module docstring.

    The ledger's own holders are assumed to use what they hold, so their part
    is not counted twice; a holder using more than it booked is counted as
    outside load, which is the truth about the machine either way.
    """
    reader = read_load or read_busy_fraction
    try:
        busy = reader()
    except OSError as exc:
        return ExternalLoad(cpus=ceiling_cpus, error=f"could not read cpu utilisation: {exc}")
    if not 0.0 <= busy <= 1.0:
        return ExternalLoad(cpus=ceiling_cpus, error=f"cpu busy fraction read as {busy}")
    return ExternalLoad(cpus=round(max(0.0, busy * ncpu - held_cpus), 2))


def _sysctl_into(name: bytes, value: ctypes.c_uint64 | ctypes.Structure) -> None:
    """Fill `value` from macOS's `sysctlbyname`, raising OSError when it cannot."""
    libc = _darwin_host().libc
    size = ctypes.c_size_t(ctypes.sizeof(value))
    if libc.sysctlbyname(name, ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, f"sysctlbyname({name.decode()}) failed: {os.strerror(errno)}")


def _read_physical_memory() -> int:
    """Physical memory in bytes, read in-process.

    macOS has no `os.sysconf` name for it, so this asks libc's `sysctlbyname`
    directly. It used to fork `sysctl -n hw.memsize` with a 5s timeout, and on a
    box under memory pressure — exactly when capacity matters — spawning the
    process alone outran the timeout (2026-10-03, load average ~28). The value
    is constant for the machine's uptime; reading it should not need a process.
    """
    if not _ON_DARWIN:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    value = ctypes.c_uint64(0)
    _sysctl_into(b"hw.memsize", value)
    return value.value


@dataclass(frozen=True)
class HostMemory:
    """What the machine's memory is doing now, in bytes; None is "could not be read".

    `used` is what cannot be handed out without evicting somebody:

    - macOS: app memory (anonymous pages less purgeable) + wired + the pages the
      compressor occupies. That is Activity Monitor's "Memory Used". File cache
      is left out, because the kernel drops it on demand; `top`'s "used" counts
      it, so `top` reads higher.
    - Linux: `MemTotal - MemAvailable`, which leaves out reclaimable cache too.
      zram's pool is inside it, as the compressor is on macOS.

    `swap_used` is beside it, not in it: swapped-out memory occupies the disk,
    so a machine deep in swap can show the same `used` as a merely busy one.
    The two are read separately and fail separately, each naming itself in
    `error`.
    """

    total: int | None = None
    used: int | None = None
    swap_used: int | None = None
    error: str = ""

    def as_dict(self) -> dict[str, int | str | None]:
        def mb(value: int | None) -> int | None:
            return None if value is None else round(value / _BYTES_PER_MB)

        return {
            "total_mb": mb(self.total),
            "used_mb": mb(self.used),
            "swap_used_mb": mb(self.swap_used),
            "error": self.error,
        }


_HOST_VM_INFO64 = 4  # <mach/host_info.h>
_MEMINFO = "/proc/meminfo"


class _VmStatistics64(ctypes.Structure):
    """`struct vm_statistics64` of <mach/vm_statistics.h> up to its rev1 fields;
    the kernel fills as much of a longer struct as the count passed asks for."""

    _fields_ = [
        ("free_count", ctypes.c_uint32),
        ("active_count", ctypes.c_uint32),
        ("inactive_count", ctypes.c_uint32),
        ("wire_count", ctypes.c_uint32),
        ("zero_fill_count", ctypes.c_uint64),
        ("reactivations", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("pageouts", ctypes.c_uint64),
        ("faults", ctypes.c_uint64),
        ("cow_faults", ctypes.c_uint64),
        ("lookups", ctypes.c_uint64),
        ("hits", ctypes.c_uint64),
        ("purges", ctypes.c_uint64),
        ("purgeable_count", ctypes.c_uint32),
        ("speculative_count", ctypes.c_uint32),
        ("decompressions", ctypes.c_uint64),
        ("compressions", ctypes.c_uint64),
        ("swapins", ctypes.c_uint64),
        ("swapouts", ctypes.c_uint64),
        ("compressor_page_count", ctypes.c_uint32),
        ("throttled_count", ctypes.c_uint32),
        ("external_page_count", ctypes.c_uint32),
        ("internal_page_count", ctypes.c_uint32),
        ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
    ]


class _XswUsage(ctypes.Structure):
    """`struct xsw_usage` of <sys/sysctl.h>, what `vm.swapusage` returns."""

    _fields_ = [
        ("total", ctypes.c_uint64),
        ("avail", ctypes.c_uint64),
        ("used", ctypes.c_uint64),
        ("pagesize", ctypes.c_uint32),
        ("encrypted", ctypes.c_uint32),
    ]


def _darwin_used_bytes(stats: _VmStatistics64, page_size: int) -> int:
    app = stats.internal_page_count - stats.purgeable_count
    return (app + stats.wire_count + stats.compressor_page_count) * page_size


def _read_darwin_used() -> int:
    host = _darwin_host()
    stats = _VmStatistics64()
    count = ctypes.c_uint32(ctypes.sizeof(stats) // ctypes.sizeof(ctypes.c_uint32))
    status = host.libc.host_statistics64(
        host.port, _HOST_VM_INFO64, ctypes.byref(stats), ctypes.byref(count)
    )
    if status != 0:
        raise OSError(f"host_statistics64(HOST_VM_INFO64) returned kern_return_t {status}")
    return _darwin_used_bytes(stats, os.sysconf("SC_PAGE_SIZE"))


def _read_darwin_swap() -> int:
    swap = _XswUsage()
    _sysctl_into(b"vm.swapusage", swap)
    return swap.used


def _meminfo_difference(text: str, whole: str, free: str) -> int:
    """`whole - free` of `/proc/meminfo`, in bytes. The file is in kB."""
    fields: dict[str, int] = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        if name in (whole, free):
            fields[name] = int(rest.split()[0]) * 1024
    missing = [name for name in (whole, free) if name not in fields]
    if missing:
        raise OSError(f"{_MEMINFO} has no {' or '.join(missing)}")
    return fields[whole] - fields[free]


def _read_meminfo() -> str:
    with open(_MEMINFO, encoding="ascii") as handle:
        return handle.read()


def _read_used_memory() -> int:
    if _ON_DARWIN:
        return _read_darwin_used()
    return _meminfo_difference(_read_meminfo(), "MemTotal", "MemAvailable")


def _read_swap() -> int:
    if _ON_DARWIN:
        return _read_darwin_swap()
    return _meminfo_difference(_read_meminfo(), "SwapTotal", "SwapFree")


def read_host_memory(
    *,
    read_total: MemoryReader = _read_physical_memory,
    read_used: MemoryReader = _read_used_memory,
    read_swap: MemoryReader = _read_swap,
) -> HostMemory:
    """Measure memory now, for the board. A few system calls; nothing is spawned.

    Zero swap is an answer. Zero memory, total or used, is not: no running
    machine has it, so it is reported as a failed read.
    """
    errors: list[str] = []

    def measure(name: str, read: MemoryReader, *, least: int) -> int | None:
        try:
            value = read()
        except (OSError, ValueError, IndexError) as exc:
            errors.append(f"could not read {name}: {exc}")
            return None
        if value < least:
            errors.append(f"{name} read as {value} bytes")
            return None
        return value

    total = measure("physical memory", read_total, least=1)
    used = measure("memory in use", read_used, least=1)
    swap_used = measure("swap in use", read_swap, least=0)
    error = "; ".join(errors)
    if error:
        logger.warning("Host memory probe failed: %s", error)
    return HostMemory(total=total, used=used, swap_used=swap_used, error=error)


@dataclass(frozen=True)
class HostProbe:
    """The machine's size, or why it could not be read. Never `(0, 0)` for "unknown"."""

    ncpu: int = 0
    mem_total_bytes: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


def probe_host(*, read_memory: MemoryReader = _read_physical_memory) -> HostProbe:
    ncpu = os.cpu_count() or 0
    if ncpu <= 0:
        return HostProbe(error="os.cpu_count() could not determine the cpu count")
    try:
        memory = read_memory()
    except (OSError, ValueError) as exc:
        return HostProbe(error=f"could not read physical memory: {exc}")
    if memory <= 0:
        return HostProbe(error=f"physical memory read as {memory} bytes")
    return HostProbe(ncpu=ncpu, mem_total_bytes=memory)


def resolve_host_ceiling(
    *,
    read_memory: MemoryReader = _read_physical_memory,
    now: datetime | None = None,
    previous: Ceiling | None = None,
) -> Ceiling:
    """The host ceiling to enforce, and where it came from. See the module docstring."""
    stamp = now or datetime.now(timezone.utc)
    if settings.host_capacity_cpus > 0 and settings.host_capacity_memory_mb > 0:
        return Ceiling(
            cpus=settings.host_capacity_cpus,
            memory_mb=settings.host_capacity_memory_mb,
            leases=settings.host_capacity_max_leases,
            source=DockerCeilingSource.CONFIG_OVERRIDE,
            probed_at=stamp,
        )

    probe = probe_host(read_memory=read_memory)
    if probe.ok:
        headroom = settings.host_capacity_headroom
        return Ceiling(
            cpus=max(0.0, round(probe.ncpu * headroom - settings.host_reserved_cpus, 2)),
            memory_mb=max(
                0,
                int(probe.mem_total_bytes / _BYTES_PER_MB * headroom)
                - settings.host_reserved_memory_mb,
            ),
            leases=settings.host_capacity_max_leases,
            source=DockerCeilingSource.PROBE,
            probed_at=stamp,
        )

    logger.warning("Host capacity probe failed: %s", probe.error)
    return failed_probe_ceiling(previous, probe.error)


def host_external_load(
    ceiling: Ceiling,
    *,
    held_cpus: float,
    read_load: LoadReader | None = None,
    read_loadavg: Callable[[], tuple[float, float, float]] | None = None,
) -> ExternalLoad:
    """The outside load to record beside `ceiling`; zero where it is not measured.

    Not measured when the gate is switched off, when an operator set the ceiling
    by hand (an override is a budget its owner chose, load included), or when
    the ceiling is unknown — which refuses every claim on its own.
    """
    if not settings.host_load_aware or not ceiling.known:
        return ExternalLoad(cpus=0.0)
    if ceiling.source is DockerCeilingSource.CONFIG_OVERRIDE:
        return ExternalLoad(cpus=0.0)
    ncpu = os.cpu_count() or 0
    if ncpu <= 0:
        return ExternalLoad(
            cpus=ceiling.cpus, error="os.cpu_count() could not determine the cpu count"
        )
    load = external_cpus(
        ncpu=ncpu, ceiling_cpus=ceiling.cpus, held_cpus=held_cpus, read_load=read_load
    )
    if load.error:
        logger.warning("Host load probe failed, counting the host as busy: %s", load.error)
    try:
        per_cpu = round((read_loadavg or os.getloadavg)()[0] / ncpu, 2)
    except OSError as exc:
        # The patience then stays at its base, as it was before it scaled: the
        # claim is still held back by the busy cores read above.
        logger.warning("Host load average unreadable; patience stays at its base: %s", exc)
        return replace(load, error="; ".join(e for e in (load.error, f"load average: {exc}") if e))
    return replace(load, load_per_cpu=per_cpu)
