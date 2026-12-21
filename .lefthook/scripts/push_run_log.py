#!/usr/bin/env python3
"""How long each pre-push server run took, and which ones ran the full suite.

A push runs at most a budget of test files (push-base.sh), so a full-suite
run on a push is a mapping gap or an operator's choice, never the default. On
2026-11-25 pre-push suites held capacity for 1-4 hours each, and nobody saw it
creep: each run was one slow push. This keeps one line per run so a gap that
forces full runs shows up as a count, and a creeping push as a median.

    push_run_log.py record --repo PATH --elapsed S --budget S --exit N
                           [--files N] [--full-suite-reason TEXT] [--requested]
                           [--durations FILE] [--test-count FILE]
    push_run_log.py report --repo PATH [--days 7]

`server-tests.sh` records every push run (not a landing) when it exits. Lines
live in the git common directory beside the pass receipts (pass_receipt.py), so
worktrees share them and none is committed. Lines older than `KEEP_DAYS` are
dropped on each write.

A run that reached pytest also carries what the workspace Metrics page reads:
`tests`, how many tests pytest collected, read from pytest_push_progress.py's
count file, and `file_seconds`, the per-file test time
(pytest_file_durations.py), largest first, kept only for files at or over `FILE_SECONDS_FLOOR` and at most
`FILE_SECONDS_KEPT` of them so a full-suite line stays small.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

LOG = "loregarden-push-runs.jsonl"
KEEP_DAYS = 30
DAY = 24 * 3600
#: A file under this many seconds of test time is noise on the Metrics page.
FILE_SECONDS_FLOOR = 0.5
#: The most files one run keeps; a full suite has several hundred.
FILE_SECONDS_KEPT = 100


def _store(repo: Path) -> Path:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    done = subprocess.run(
        [
            "git",
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ],  # py-git: allow - stdlib-only hook script
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(done.stdout.strip()) / LOG


def _entries(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


def record(repo: Path, entry: dict, now: float) -> Path:
    """Append one run, dropping lines older than `KEEP_DAYS`. Replaced by rename."""
    log = _store(repo)
    kept = [old for old in _entries(log) if now - old["at"] <= KEEP_DAYS * DAY]
    kept.append({"at": now, **entry})
    partial = log.with_name(f"{log.name}.{os.getpid()}.tmp")
    partial.write_text("".join(json.dumps(item) + "\n" for item in kept), encoding="utf-8")
    os.replace(partial, log)
    return log


def _read_json(path: Path | None, what: str):
    """The JSON at `path`; None when no path was named or pytest never wrote it.

    A file that exists and cannot be read is said on stderr: the run is still
    recorded, only without this part.
    """
    if path is None or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"push_run_log: could not read the {what} in {path}: {exc}", file=sys.stderr)
        return None


def measured(durations: Path | None, test_count: Path | None) -> dict:
    """What pytest itself measured for this run: its test count and slowest files."""
    found: dict = {}
    count = _read_json(test_count, "test count")
    if count is not None:
        try:
            found["tests"] = int(count["count"])
        except (KeyError, TypeError, ValueError) as exc:
            print(
                f"push_run_log: the test count in {test_count} has no count: {exc!r}",
                file=sys.stderr,
            )
    recorded = _read_json(durations, "per-file durations")
    if recorded is not None:
        try:
            totals = [
                (str(name), round(float(seconds), 2)) for name, seconds in recorded["files"].items()
            ]
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            print(
                f"push_run_log: the per-file durations in {durations} are malformed: {exc!r}",
                file=sys.stderr,
            )
            return found
        totals.sort(key=lambda item: item[1], reverse=True)
        found["file_seconds"] = [
            [name, seconds]
            for name, seconds in totals[:FILE_SECONDS_KEPT]
            if seconds >= FILE_SECONDS_FLOOR
        ]
    return found


def summarize(entries: list[dict], now: float, days: int) -> dict:
    recent = [entry for entry in entries if now - entry["at"] <= days * DAY]
    fallbacks = [e for e in recent if e.get("full_suite_reason") and not e.get("requested")]
    elapsed = [entry["elapsed"] for entry in recent]
    return {
        "days": days,
        "runs": len(recent),
        "median_seconds": statistics.median(elapsed) if elapsed else None,
        "over_budget": sum(1 for entry in recent if entry["elapsed"] > entry["budget"]),
        "full_suite_fallbacks": len(fallbacks),
        "full_suite_requested": sum(1 for entry in recent if entry.get("requested")),
        "fallback_reasons": sorted({entry["full_suite_reason"] for entry in fallbacks}),
    }


def _report(repo: Path, days: int) -> int:
    summary = summarize(_entries(_store(repo)), time.time(), days)
    median = summary["median_seconds"]
    print(
        f"pre-push, last {days} days: {summary['runs']} run(s), median "
        f"{'n/a' if median is None else f'{median:.0f}s'}, {summary['over_budget']} over budget, "
        f"{summary['full_suite_fallbacks']} full-suite fallback(s), "
        f"{summary['full_suite_requested']} full run(s) asked for"
    )
    for reason in summary["fallback_reasons"]:
        print(f"  fallback: {reason}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--repo", required=True, type=Path)
    rec.add_argument("--elapsed", required=True, type=int)
    rec.add_argument("--budget", required=True, type=int)
    rec.add_argument("--exit", required=True, type=int)
    rec.add_argument("--files", type=int, default=0)
    rec.add_argument("--full-suite-reason", default="")
    rec.add_argument("--requested", action="store_true")
    rec.add_argument("--durations", default="", help="pytest_file_durations.py's file")
    rec.add_argument("--test-count", default="", help="pytest_push_progress.py's count file")
    rep = sub.add_parser("report")
    rep.add_argument("--repo", required=True, type=Path)
    rep.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    repo = args.repo.resolve()
    if args.command == "report":
        return _report(repo, args.days)
    record(
        repo,
        {
            "elapsed": args.elapsed,
            "budget": args.budget,
            "exit": args.exit,
            "files": args.files,
            "full_suite_reason": args.full_suite_reason,
            "requested": args.requested,
            **measured(
                Path(args.durations) if args.durations else None,
                Path(args.test_count) if args.test_count else None,
            ),
        },
        time.time(),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
