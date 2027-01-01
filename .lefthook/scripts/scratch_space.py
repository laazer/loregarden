#!/usr/bin/env python3
"""How much scratch a suite actually uses, and whether the volume still has it.

On this machine `TMPDIR` is a small scratch volume, and a pre-push suite that
runs out of room on it dies inside whatever test happened to be writing — a
`shutil.copy` of the seeded database, most often — so ENOSPC reads as a flaky
test and is not one (lg-carry-product-3354).

Guessing the requirement would be worse than nothing, so it is measured:
`server-tests.sh` records the size of its own basetemp when it exits, and the
requirement is the largest run seen in the window. With nothing measured yet
there is no requirement and nothing is reported — a number nobody measured is
not a threshold.

    scratch_space.py record --repo PATH --volume PATH --bytes N
    scratch_space.py need   --repo PATH [--json]
    scratch_space.py check  --repo PATH --path PATH [--json]

`check` exits 1 when the volume holding `--path` has less free space than the
measured requirement, and prints the volume, its free bytes and the reaper to
run. Lines live in the git common directory beside the pass receipts
(pass_receipt.py), so worktrees share them and none is committed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

LOG = "loregarden-scratch-runs.jsonl"
KEEP_DAYS = 30
DAY = 24 * 3600
REAPER = ".lefthook/scripts/reap-pytest-temps.sh"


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


def record(log: Path, entry: dict, now: float) -> Path:
    """Append one run's measurement, dropping lines older than `KEEP_DAYS`."""
    kept = [old for old in _entries(log) if now - old["at"] <= KEEP_DAYS * DAY]
    kept.append({"at": now, **entry})
    partial = log.with_name(f"{log.name}.{os.getpid()}.tmp")
    partial.write_text("".join(json.dumps(item) + "\n" for item in kept), encoding="utf-8")
    os.replace(partial, log)
    return log


def measured_need(entries: list[dict], now: float, days: int = KEEP_DAYS) -> dict:
    """The largest basetemp seen in the window: what one suite is known to take.

    Returns `bytes: None` when nothing has been measured — there is no
    requirement to compare against, and a default would be a guess.
    """
    recent = [e for e in entries if now - e["at"] <= days * DAY and e.get("bytes")]
    if not recent:
        return {"bytes": None, "runs": 0, "volumes": []}
    return {
        "bytes": max(int(e["bytes"]) for e in recent),
        "runs": len(recent),
        "volumes": sorted({e["volume"] for e in recent if e.get("volume")}),
    }


def _mib(value: int | None) -> str:
    return "unmeasured" if value is None else f"{value / (1024 * 1024):.0f} MiB"


def check(path: Path, need: dict) -> tuple[bool, dict]:
    """Free space on the volume holding `path`, against the measured need."""
    usage = shutil.disk_usage(path)
    want = need["bytes"]
    ok = want is None or usage.free >= want
    return ok, {
        "path": str(path),
        "free_bytes": usage.free,
        "total_bytes": usage.total,
        "need_bytes": want,
        "measured_runs": need["runs"],
        "ok": ok,
    }


def _check(repo: Path, path: Path, as_json: bool) -> int:
    need = measured_need(_entries(_store(repo)), time.time())
    ok, verdict = check(path, need)
    if as_json:
        print(json.dumps(verdict))
    elif ok:
        print(
            f"scratch: {path} has {_mib(verdict['free_bytes'])} free; "
            f"one suite has needed at most {_mib(verdict['need_bytes'])} "
            f"over {verdict['measured_runs']} measured run(s)"
        )
    else:
        print(
            f"NO SPACE: {path} has {_mib(verdict['free_bytes'])} free, and one suite has "
            f"needed up to {_mib(verdict['need_bytes'])} over {verdict['measured_runs']} "
            f"measured run(s). This is ENOSPC on the scratch volume, not a test defect: "
            f"a suite that fills it dies inside whichever test was writing. "
            f"Abandoned temps this repository owns were already reaped. "
            "Free space on {path}, then retry. Hand reaper: .lefthook/scripts/reap-pytest-temps.sh".format(
                path=path
            ),
            file=sys.stderr,
        )
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--repo", required=True, type=Path)
    rec.add_argument("--volume", required=True)
    rec.add_argument("--bytes", required=True, type=int)
    nee = sub.add_parser("need")
    nee.add_argument("--repo", required=True, type=Path)
    nee.add_argument("--json", action="store_true")
    chk = sub.add_parser("check")
    chk.add_argument("--repo", required=True, type=Path)
    chk.add_argument("--path", required=True, type=Path)
    chk.add_argument("--json", action="store_true")
    args = parser.parse_args()
    repo = args.repo.resolve()
    if args.command == "record":
        record(_store(repo), {"volume": args.volume, "bytes": args.bytes}, time.time())
        return 0
    if args.command == "need":
        need = measured_need(_entries(_store(repo)), time.time())
        print(json.dumps(need) if args.json else f"scratch: one suite needs {_mib(need['bytes'])}")
        return 0
    return _check(repo, args.path, args.json)


if __name__ == "__main__":
    sys.exit(main())
