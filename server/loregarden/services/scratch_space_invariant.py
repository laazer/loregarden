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
short volume with nothing abandoned on it is not reported at all: there would
be nothing to repair, and a violation whose repair frees nothing refires on
every pass forever. The hooks still refuse the run itself in that case, naming
the volume and the reaper.
"""

from __future__ import annotations

import json
import logging
import os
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
#: Mirrors LOREGARDEN_PYTEST_TEMP_STALE_MINUTES's default in pytest-temp-reap.sh.
STALE_MINUTES = 30
#: Mirrors LOREGARDEN_JEST_CACHE_STALE_MINUTES's default in pytest-temp-reap.sh.
JEST_CACHE_STALE_MINUTES = 1440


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


def abandoned_roots(volume: str, now: float) -> list[Path]:
    """Run temps on ``volume`` this pass may remove: the reaper's rule, read in Python.

    A root whose stamped owner is alive is a run in progress, and an unstamped
    one may belong to a run that has not stamped yet; both are left alone. Same
    rule as `.lefthook/scripts/pytest-temp-reap.sh`, which is what actually
    removes them — including the two roots that filled this machine's volume on
    2026-12-15: pytest's default `pytest-of-*/pytest-N` basetemps, which pytest
    prunes only to its last three, and jest's `jest_dx` transform caches. If
    this read were narrower than the reaper, the invariant would stay silent on
    a volume the repair could still free, which is the state it exists to catch.
    """
    try:
        candidates = sorted(Path(volume).glob("loregarden-pytest-*"))
    except OSError as exc:
        logger.warning("scratch space: cannot list run temps on %s: %s", volume, exc)
        return []
    abandoned = []
    for root in candidates:
        if not root.is_dir():
            continue
        owner = root / "owner.pid"
        if owner.is_file():
            try:
                pid = int(owner.read_text(encoding="utf-8").strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid > 0 and _alive(pid):
                continue
        else:
            try:
                age = now - root.stat().st_mtime
            except OSError:  # removed under us by the reaper or another run
                continue
            if age <= STALE_MINUTES * 60:
                continue
        abandoned.append(root)
    abandoned.extend(_finished_default_basetemps(volume, now))
    abandoned.extend(_stale_jest_caches(volume, now))
    return abandoned


def _finished_default_basetemps(volume: str, now: float) -> list[Path]:
    """pytest's own `pytest-of-<user>/pytest-N` roots the reaper may remove.

    The run pytest is writing now is the one its `current` symlink points at;
    every other root older than the staleness window belongs to a finished run.
    """
    found: list[Path] = []
    try:
        parents = sorted(Path(volume).glob("pytest-of-*"))
    except OSError as exc:
        logger.warning("scratch space: cannot list pytest basetemps on %s: %s", volume, exc)
        return []
    for parent in parents:
        if not parent.is_dir():
            continue
        current = ""
        link = parent / "current"
        try:
            if link.is_symlink():
                current = Path(os.readlink(link)).name
        except OSError as exc:
            logger.warning("scratch space: cannot read %s: %s", link, exc)
        try:
            roots = sorted(parent.glob("pytest-[0-9]*"))
        except OSError as exc:
            logger.warning("scratch space: cannot list %s: %s", parent, exc)
            continue
        for root in roots:
            if not root.is_dir() or root.name == current:
                continue
            if not _older_than(root, STALE_MINUTES, now):
                continue
            found.append(root)
    return found


def _stale_jest_caches(volume: str, now: float) -> list[Path]:
    """Jest transform caches the reaper may drop; they regenerate on the next run."""
    try:
        caches = sorted((Path(volume) / "jest_dx").glob("jest-transform-cache-*"))
    except OSError as exc:
        logger.warning("scratch space: cannot list jest caches on %s: %s", volume, exc)
        return []
    return [
        cache
        for cache in caches
        if cache.is_dir() and _older_than(cache, JEST_CACHE_STALE_MINUTES, now)
    ]


def _older_than(path: Path, minutes: int, now: float) -> bool:
    try:
        return now - path.stat().st_mtime > minutes * 60
    # silent-ok: a root removed under us by the reaper or a concurrent run is
    # already reclaimed, which is the same answer as 'nothing to free here'.
    except OSError:
        return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:  # silent-ok: a gone pid is the answer, not a failure
        return False
    except PermissionError:  # alive, owned by another user
        return True
    except OSError as exc:
        logger.warning("scratch space: cannot tell whether pid %s is alive: %s", pid, exc)
        return True
    return True


def scratch_volumes_hold_a_suite(session: Session) -> list[Violation]:  # noqa: ARG001 — filesystem state
    """Volumes short of one suite that this pass can do something about.

    A volume short of the need with nothing abandoned on it is not reported:
    the space belongs to live runs or to files that are not ours, the reaper
    would free nothing, and a report that cannot be repaired would refire on
    every pass forever. That case is not unseen — `server-tests.sh` refuses the
    run itself, before pytest writes a byte, naming the volume and the reaper
    (AC3) — it is simply not this pass's to fix.
    """
    now = time.time()
    need = measured_need(_ledger_path(), now)
    if need["bytes"] is None:
        return []
    violations = []
    for volume in need["volumes"]:
        free = _free_bytes(volume)
        if free is None or free >= need["bytes"]:
            continue
        abandoned = abandoned_roots(volume, now)
        if not abandoned:
            continue
        violations.append(
            Violation(
                subject_id=volume,
                ticket_id=None,
                entered_at=None,
                detail=(
                    f"{volume} has {free // (1024 * 1024)} MiB free; one test suite has "
                    f"needed up to {need['bytes'] // (1024 * 1024)} MiB, and "
                    f"{len(abandoned)} abandoned run temp(s) are still on it. A suite run "
                    f"now fails with ENOSPC inside whichever test is writing."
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
