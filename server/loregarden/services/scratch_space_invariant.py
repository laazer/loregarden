"""Invariant: the scratch volume still holds the room one test suite needs.

`TMPDIR` on this machine is a small scratch volume, and every pre-push and land
run writes its pytest basetemp there. When it fills, the suite dies inside
whichever test happened to be writing — ENOSPC reads as a flaky test and is not
one (lg-carry-product-3354). The hooks now say so themselves, but only once a
run has already been attempted; this pass notices before anyone pushes.

The requirement is measured, not guessed: `server-tests.sh` records the size of
its own basetemp on the way out (`.lefthook/scripts/scratch_space.py`), and the
requirement is the largest run in the window. With nothing measured there is no
requirement, and this invariant reports nothing — a number nobody measured is
not a threshold worth waking anyone for.

The repair runs the same reaper the hooks call, which removes the run temps no
live process owns. Space taken by anything else is not ours to reclaim, so a
volume still short after the repair is reported again next pass.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import InvariantReentry
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session

logger = logging.getLogger(__name__)

LEDGER = "loregarden-scratch-runs.jsonl"
KEEP_DAYS = 30
DAY = 24 * 3600
REAPER = Path(".lefthook/scripts/reap-pytest-temps.sh")


def _ledger_path() -> Path | None:
    """The shared ledger the hooks write, beside the pass receipts."""
    from loregarden.services.workspace_integration import git_common_dir

    result = git_common_dir(settings.repo_root)
    if result.returncode != 0:
        logger.warning(
            "scratch space: cannot find loregarden's git common dir from %s: %s",
            settings.repo_root,
            result.stderr.strip(),
        )
        return None
    return Path(result.stdout.strip()) / LEDGER


def measured_need(path: Path | None, now: float) -> dict:
    """Largest basetemp measured in the window, and the volumes it was measured on.

    `bytes` is None when nothing has been measured: no requirement, nothing to
    check. A malformed line is skipped with a warning rather than failing the
    pass — the ledger is a measurement, not control-plane state.
    """
    if path is None or not path.exists():
        return {"bytes": None, "volumes": []}
    runs: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            runs.append(json.loads(line))
        except ValueError:
            logger.warning("scratch space: skipping unreadable line in %s", path)
    recent = [r for r in runs if now - r.get("at", 0) <= KEEP_DAYS * DAY and r.get("bytes")]
    if not recent:
        return {"bytes": None, "volumes": []}
    return {
        "bytes": max(int(r["bytes"]) for r in recent),
        "volumes": sorted({r["volume"] for r in recent if r.get("volume")}),
    }


def _free_bytes(volume: str) -> int | None:
    try:
        return shutil.disk_usage(volume).free
    except OSError as exc:
        logger.warning("scratch space: cannot read free space on %s: %s", volume, exc)
        return None


def scratch_volumes_hold_a_suite(session: Session) -> list[Violation]:  # noqa: ARG001 — filesystem state
    """Volumes the hooks have measured a suite on that no longer hold one."""
    now = time.time()
    need = measured_need(_ledger_path(), now)
    if need["bytes"] is None:
        return []
    violations = []
    for volume in need["volumes"]:
        free = _free_bytes(volume)
        if free is None or free >= need["bytes"]:
            continue
        violations.append(
            Violation(
                subject_id=volume,
                ticket_id=None,
                entered_at=None,
                detail=(
                    f"{volume} has {free // (1024 * 1024)} MiB free; one test suite has "
                    f"needed up to {need['bytes'] // (1024 * 1024)} MiB. A suite run now "
                    f"fails with ENOSPC inside whichever test is writing."
                ),
            )
        )
    return violations


def reap_scratch_volumes(session: Session, violations: Sequence[Violation]) -> int:  # noqa: ARG001
    """Run the hooks' own reaper on each short volume; report what it could not free."""
    if not violations:
        return 0
    reaper = settings.repo_root / REAPER
    if not reaper.is_file():
        logger.warning("scratch space: no reaper at %s; nothing to repair with", reaper)
        return 0
    freed = 0
    for violation in violations:
        done = subprocess.run(  # noqa: S603 — a fixed script in this repository
            [str(reaper), violation.subject_id],
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        if done.returncode != 0:
            logger.warning(
                "scratch space: reaper failed on %s: %s", violation.subject_id, done.stderr.strip()
            )
            continue
        if (free := _free_bytes(violation.subject_id)) is not None:
            logger.info(
                "scratch space: reaped %s, %s MiB free (%s)",
                violation.subject_id,
                free // (1024 * 1024),
                done.stdout.strip() or "nothing abandoned to remove",
            )
        freed += 1
    return freed


SCRATCH_VOLUMES_HOLD_A_SUITE = Invariant(
    name="scratch_volumes_hold_a_suite",
    ticket="lg-carry-product-3354",
    statement=(
        "every volume a test suite has been measured on still has the free space one suite needs"
    ),
    detect=scratch_volumes_hold_a_suite,
    repair=reap_scratch_volumes,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "a scratch volume fills from legitimate concurrent runs and from runs killed before "
        "their trap could remove a basetemp; the reaper reduces it and cannot prevent it"
    ),
    since=date(2026, 12, 15),
)
