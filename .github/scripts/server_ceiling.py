"""The server suite's 30-minute ceiling, read at a fast runner's speed.

GitHub hands each server shard one of two kinds of runner, about 1.4x apart.
Over 36 runs to 2026-12-22 the raw total swung 22.9-33.3 minutes while the same
tests took 22.1-23.4 minutes measured against their own times on fast runners,
so a pull request failed the ceiling on which runners it drew.

The ceiling therefore divides each shard's wall time by that shard's speed. The
speed is read the way the client's suite-time check reads it
(`runner_calibration.files_speed`: the median of each file's time against a
baseline) and held to what the shard's runner benchmark allows
(`runner_calibration.cap`), so a change that slows every file still counts.

The baseline is not main's median (`suite_timing.py check` uses that): the
median of main's runs is taken from whichever runners they drew, and when slow
ones were most of the draws it moved to a slow runner's time. Here each file's
time is the `FAST_PERCENTILE` of main's runs, which stays on the fast runners
while enough of the draws are fast.

With no stored baseline to read, the wall times are held to the ceiling as they
are, which is never looser than before.
"""

from __future__ import annotations

import json
from pathlib import Path

from lore_eden.testing import profile_delta

#: Where in main's runs each file's fast-runner time is read: of the ten runs a
#: baseline keeps, the second fastest, so it needs two fast draws per file and
#: one unusually fast run moves nothing. Replayed 2026-12-22 over 36 runs whose
#: fast share fell from 69% to 40%: at 0.25 the total crept 23.5 -> 25.7 minutes
#: as fast draws thinned; at this it held 22.7-24.6.
FAST_PERCENTILE = 0.1
#: A file needs this many of main's runs before its percentile is used.
FAST_MIN_RUNS = 3
#: The speeds a shard may be read at against fast-runner time: measured
#: 2026-12-22 over 144 shards as 0.89-1.86, 143 of them at 1.58 or below. A shard
#: is never read as faster than a fast runner, so a fast one is held as it ran,
#: and one slower than this counts the rest as growth.
CEILING_RUNNER_SPEED = (1.0, 1.6)
#: The shard's runner benchmark, beside its profile in `profile-server-N`.
SHARD_BENCH_FILE = "server-runner.json"
#: The shard runner's CPU, recorded for reading which runners are which.
SHARD_MACHINE_FILE = "server-machine.json"
#: The key a collected server profile carries its shard's benchmark under. Not
#: `runner`: `suite_timing.py check` reads that per suite, and server shards ran
#: on different runners.
SHARD_RUNNER = "shard_runner"


def _server_files(profiles: list[dict]) -> dict[str, float]:
    server = [p for p in profiles if p.get("suite") == "server"]
    if not server:
        return {}
    return profile_delta.measure(server)["server"].files


def fast_files(runs: list[list[dict]]) -> dict[str, float]:
    """Each server file's `FAST_PERCENTILE` time over `runs` (each a run's profiles)."""
    seen: dict[str, list[float]] = {}
    for profiles in runs:
        for path, seconds in _server_files(profiles).items():
            seen.setdefault(path, []).append(seconds)
    fast = {}
    for path, times in seen.items():
        if len(times) >= FAST_MIN_RUNS:
            times.sort()
            fast[path] = times[round(FAST_PERCENTILE * (len(times) - 1))]
    return fast


def shard_readings(runs: list[list[dict]]) -> list[tuple[dict[str, float], dict | None]]:
    """Each server shard's per-file seconds and benchmark reading, run by run."""
    readings = []
    for profiles in runs:
        for profile in profiles:
            if profile.get("suite") == "server":
                bench = profile.get(SHARD_RUNNER)
                readings.append(
                    (
                        profile_delta.measure([profile])["server"].files,
                        bench if type(bench) is dict else None,
                    )
                )
    return readings


def shard_speed(
    calibration, suite: dict, files: dict[str, float], bench: dict | None
) -> tuple[float, str]:
    """The shard's speed against fast-runner time, and a line saying how it was read."""
    read = calibration.files_speed(suite["fast_files"], files)
    if read is None:
        return 1.0, (
            f"held as it ran: fewer than {calibration.SPEED_MIN_FILES} files of "
            f"{calibration.SPEED_FILE_SECONDS:.0f}s or more to read its speed from"
        )
    low, high = CEILING_RUNNER_SPEED
    speed = min(max(read[0], low), high)
    clamped = " (clamped to the speeds runners show)" if speed != read[0] else ""
    note = f"files took {read[0]:.2f}x a fast runner's time over {read[1]} files{clamped}"
    if bench is not None or SHARD_RUNNER in suite:
        speed, benched = calibration.cap(suite.get(SHARD_RUNNER), speed, bench)
        note += f"; {benched}"
    return speed, note


def shard_inputs(shard: Path, reading) -> tuple[dict[str, float], dict | None, str | None]:
    """A downloaded shard's per-file seconds and benchmark, and why either is missing."""
    try:
        profile = json.loads((shard / "server.json").read_text(encoding="utf-8"))
        files = profile_delta.measure([profile])["server"].files
    except (OSError, json.JSONDecodeError, KeyError, profile_delta.ProfileError) as exc:
        return {}, None, f"no readable server.json: {exc}"
    bench = reading(shard / SHARD_BENCH_FILE)
    return files, bench if type(bench) is dict else None, None
