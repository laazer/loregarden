#!/usr/bin/env python3
"""Run a command, and stop it past a wall-clock limit unless it is still making progress.

    wall_limit.py --seconds N [--stall S] [--elapsed S] [--durations FILE] -- command…

server-tests.sh runs pytest under it, on a push and in land verification. The
limit is 30 minutes (the operator's, 2026-11-25, after pre-push suites held
capacity for 1-4 hours each). A busy machine makes a healthy run pass it, so at
the limit a run that finished a test in the last `--stall` seconds goes on until
it ends or nothing finishes for that long (the operator's, 2026-12-30). It says
so, and leaves a marker beside $LOREGARDEN_PROGRESS_FILE for the server to
announce. Without `--stall`, or with no recorded times, the limit is hard. When
it stops a run, the command's whole process group (pytest and its xdist workers) gets SIGTERM, then SIGKILL
after `GRACE_SECONDS`, and this exits `EXIT_TIMED_OUT` saying how long the run
took and which files took longest so far and which tests were still running (from
pytest_file_durations.py).

`--elapsed` is the time the caller had already spent, so the limit covers the
whole hook run, not only this command. SIGINT and SIGTERM sent to this process
are passed to the group, so an interrupted push leaves no workers behind.
Stdlib only: it runs under whichever python3 the hook finds.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

EXIT_TIMED_OUT = 124
GRACE_SECONDS = 30
SLOWEST = 5


def _recorded(durations: Path | None) -> dict:
    if durations is None or not durations.exists():
        return {}
    return json.loads(durations.read_text(encoding="utf-8"))


def slowest_files(durations: Path | None, count: int = SLOWEST) -> list[tuple[str, float]]:
    """The files that took longest so far, longest first; empty when none were recorded."""
    totals = _recorded(durations).get("files", {})
    return sorted(totals.items(), key=lambda item: (-item[1], item[0]))[:count]


def still_running(
    durations: Path | None, now: float, count: int = SLOWEST
) -> list[tuple[str, float]]:
    """Tests started and not finished, longest-running first, with seconds so far."""
    running = _recorded(durations).get("running", {})
    ages = [(test, now - started) for test, started in running.items()]
    return sorted(ages, key=lambda item: (-item[1], item[0]))[:count]


def seconds_until_stalled(durations: Path | None, stall: int, now: float) -> float:
    """How much longer a run past its limit may go; 0 when it has stalled or never reported."""
    reported_at = _recorded(durations).get("reported_at")
    return max(0.0, stall - (now - reported_at)) if reported_at is not None else 0.0


def _announce_extension(limit: int, stall: int) -> None:
    print(
        f"wall-limit: EXTENDED past {limit}s: tests are still finishing. It is stopped once "
        f"none finishes for {stall}s",
        file=sys.stderr,
        flush=True,
    )
    progress = os.environ.get("LOREGARDEN_PROGRESS_FILE", "")
    if not progress:
        return
    # The name `capacity_progress.extension_marker` reads.
    try:
        Path(f"{progress}.extended").touch()
    except OSError as exc:
        print(f"wall-limit: could not tell the queue about it: {exc}", file=sys.stderr)


def _signal_group(process: subprocess.Popen, signum: int) -> None:
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:  # silent-ok: the group already exited, which is what this asks for
        pass


def _stop(process: subprocess.Popen) -> None:
    _signal_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        _signal_group(process, signal.SIGKILL)
        process.wait()


def _report(limit: int, elapsed: float, durations: Path | None, *, stalled: int) -> None:
    why = (
        f"past its {limit}s limit, no test finished for {stalled}s (LOREGARDEN_TEST_STALL_SECONDS)"
        if stalled
        else f"no hook test run may pass {limit}s (LOREGARDEN_TEST_WALL_LIMIT_SECONDS)"
    )
    print(
        f"wall-limit: STOPPED after {elapsed / 60:.1f} min ({elapsed:.0f}s); {why}",
        file=sys.stderr,
    )
    slowest = slowest_files(durations)
    if not slowest:
        print("wall-limit: no per-file times were recorded before it stopped", file=sys.stderr)
    for name, seconds in slowest:
        print(f"wall-limit:   {seconds:7.0f}s  {name}", file=sys.stderr)
    running = still_running(durations, time.time())
    if running:
        print("wall-limit: still running when it stopped:", file=sys.stderr)
    for test, seconds in running:
        print(f"wall-limit:   {seconds:7.0f}s  {test}", file=sys.stderr)


def run(
    command: list[str], limit: int, already: float, durations: Path | None, *, stall: int = 0
) -> int:
    started = time.monotonic() - already
    process = subprocess.Popen(command, start_new_session=True)

    def forward(signum, _frame) -> None:
        _signal_group(process, signum)

    signal.signal(signal.SIGINT, forward)
    signal.signal(signal.SIGTERM, forward)
    allowed = max(0.0, limit - already)
    extended = False
    while True:
        try:
            return process.wait(timeout=allowed)
        except subprocess.TimeoutExpired:
            allowed = seconds_until_stalled(durations, stall, time.time())
            if allowed <= 0:
                _stop(process)
                _report(limit, time.monotonic() - started, durations, stalled=stall)
                return EXIT_TIMED_OUT
            if not extended:
                _announce_extension(limit, stall)
                extended = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", required=True, type=int)
    parser.add_argument("--stall", type=int, default=0)
    parser.add_argument("--elapsed", type=int, default=0)
    parser.add_argument("--durations", type=Path, default=None)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.seconds < 1:
        parser.error("needs --seconds N (positive) and a command after --")
    return run(command, args.seconds, args.elapsed, args.durations, stall=args.stall)


if __name__ == "__main__":
    sys.exit(main())
