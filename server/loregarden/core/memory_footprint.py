"""How much physical memory a process really holds.

Resident size is the wrong number on macOS: pages the kernel compressed or swapped
out leave it. The preview server that took this machine down on 2026-12-30 read
about 1.4 GB resident while holding 56 GB. The kernel's own accounting is the
*physical footprint*, the figure Activity Monitor shows and jetsam acts on. Linux
has no single counter, so its equivalent is proportional resident plus swap.

A limit the kernel enforces would be better than measuring, and macOS has none a
process can use: `setrlimit` refuses RLIMIT_AS, RLIMIT_DATA and RLIMIT_RSS below
the address space a process already maps (hundreds of GB on arm64).
"""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from functools import lru_cache
from pathlib import Path

_RUSAGE_INFO_V0 = 0


class _RusageInfoV0(ctypes.Structure):
    """`struct rusage_info_v0` from <sys/resource.h>."""

    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
    ]


@lru_cache(maxsize=1)
def _libproc() -> ctypes.CDLL:
    return ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)


def _darwin_footprint(pid: int) -> int:
    info = _RusageInfoV0()
    if _libproc().proc_pid_rusage(pid, _RUSAGE_INFO_V0, ctypes.byref(info)) == 0:
        return int(info.ri_phys_footprint)
    code = ctypes.get_errno()
    if code == errno.ESRCH:
        return 0
    raise OSError(code, os.strerror(code), f"pid {pid}")


def _linux_footprint(pid: int) -> int:
    try:
        rollup = Path(f"/proc/{pid}/smaps_rollup").read_text()
    # silent-ok: the process exited between the listing and this read, and an exited
    # process holds nothing; a read the kernel refuses is another OSError and raises.
    except (FileNotFoundError, ProcessLookupError):
        return 0
    kilobytes = 0
    for line in rollup.splitlines():
        if line.startswith(("Pss:", "SwapPss:")):
            kilobytes += int(line.split()[1])
    return kilobytes * 1024


def can_measure() -> bool:
    """Whether this platform has a footprint to read."""
    return sys.platform in ("darwin", "linux")


def footprint_bytes(pid: int) -> int:
    """The physical memory ``pid`` holds, compressed and swapped pages included.

    0 for a process that has exited: it holds nothing. Raises OSError when the
    kernel will not say, which is not the same answer.
    """
    if sys.platform == "darwin":
        return _darwin_footprint(pid)
    if sys.platform == "linux":
        return _linux_footprint(pid)
    raise OSError(errno.ENOTSUP, f"no memory footprint on {sys.platform}")
