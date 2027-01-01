"""Pin the D5 NO SPACE paragraph against free-space samples from the check window.

The shared scratch volume's free bytes move while other suites write. A later
`disk_usage` is a different sample from the one `scratch_space.py check` printed,
so comparing those two readings flakes under land-verify xdist.
"""

from __future__ import annotations

import shutil
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

# APFS free-space samples drift 1-2 MiB between two reads of a quiet volume.
D5_FREE_MIB_SLACK = 2


def mib(value: int) -> str:
    return f"{value / (1024 * 1024):.0f} MiB"


def rounded_mib(value: int) -> int:
    return int(mib(value).split()[0])


def d5_paragraph(path: Path, free: int, need: int, runs: int) -> str:
    return (
        f"NO SPACE: {path} has {mib(free)} free, and one suite has "
        f"needed up to {mib(need)} over {runs} measured run(s). This is ENOSPC on "
        f"the scratch volume, not a test defect: a suite that fills it dies inside "
        f"whichever test was writing. Abandoned temps this repository owns were "
        f"already reaped. Free space on {path}, then retry. "
        f"Hand reaper: .lefthook/scripts/reap-pytest-temps.sh"
    )


@contextmanager
def watch_free_mib(path: Path) -> Iterator[list[int]]:
    """Collect rounded free-MiB samples of `path`'s volume until the block ends."""
    samples: list[int] = []
    stop = threading.Event()

    def sample() -> None:
        samples.append(rounded_mib(shutil.disk_usage(path).free))

    def run() -> None:
        while not stop.is_set():
            sample()

    sample()
    watcher = threading.Thread(target=run, name="d5-free-watch", daemon=True)
    watcher.start()
    try:
        yield samples
    finally:
        stop.set()
        watcher.join(timeout=1)
        if watcher.is_alive():
            raise RuntimeError("d5 free-MiB watch thread did not stop")
        sample()


def assert_d5(
    text: str,
    path: Path,
    need: int,
    runs: int,
    observed_mib: Sequence[int],
) -> None:
    got = text.strip()
    sampled = shutil.disk_usage(path).free
    if got == d5_paragraph(path, sampled, need, runs):
        return
    marker = f"NO SPACE: {path} has "
    assert got.startswith(marker), got
    reported = int(got[len(marker) :].split(" MiB free", 1)[0])
    window = [*observed_mib, rounded_mib(sampled)]
    lo, hi = min(window), max(window)
    assert lo - D5_FREE_MIB_SLACK <= reported <= hi + D5_FREE_MIB_SLACK, (
        reported,
        lo,
        hi,
        got,
    )
    assert got == d5_paragraph(path, reported * 1024 * 1024, need, runs)
