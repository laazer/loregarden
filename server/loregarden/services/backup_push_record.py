"""Which integration branch tips a backup push was refused at, so it is not asked again.

`landings_reach_a_remote` re-pushed every unbacked integration branch on every
reconciliation pass, and a push runs the workspace's pre-push suite. Where that
suite fails on the branch, the push is refused the same way each time: 975
pre-push runs and 32.5 hours of held capacity from 2026-12-15 17:00Z to
2026-12-17, with "repaired 0 of 11" every pass. A refusal is therefore kept per
branch, with the tip it was made at and the hook's own words, and the branch is
pushed again only once its tip moves.

Kept in the repository's common git dir, beside the refs it is about: it
travels with the clone, needs no migration, and a reclone (which loses the
branches too) loses it with them. A record that cannot be read is logged and
read as absent, which costs one push that writes it again.

A push that only ran out of time, before any check failed, is not a refusal:
the same tip may pass on a quieter machine. It is recorded with `retry_after`,
and asked again once that has passed.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path

from loregarden.models.domain import utcnow
from loregarden.services.git.git_subprocess import git_common_dir

logger = logging.getLogger(__name__)

RECORD_FILE = "loregarden-backup-refusals.json"
#: Records kept before the backup pushed from a clean checkout of the tip. Every
#: refusal in them tested the primary checkout, not the branch, so none is kept:
#: the file is removed when found and each branch is pushed again once.
_RETIRED_FILES = ("loregarden-backup-refused.json",)


@dataclass(frozen=True)
class Refusal:
    """A backup push of ``tip`` that was refused, when, and in whose words."""

    tip: str
    at: str
    reason: str
    #: ISO time after which the tip is asked again; "" holds it until the branch moves.
    retry_after: str = ""

    def holds(self, now: str) -> bool:
        return not self.retry_after or now < self.retry_after


def _record_path(repo_root: Path) -> Path | None:
    common = git_common_dir(repo_root)
    if common is None:
        return None
    for retired in _RETIRED_FILES:
        try:
            (common / retired).unlink()
        except FileNotFoundError:  # silent-ok: the usual case; nothing to retire
            continue
        logger.warning(
            "landing backup: dropped %s; its refusals tested %s's primary checkout, not the "
            "branches, so each is pushed again",
            retired,
            repo_root,
        )
    return common / RECORD_FILE


def _read(path: Path) -> dict[str, Refusal]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {branch: Refusal(**fields) for branch, fields in raw.items()}
    except FileNotFoundError:  # silent-ok: no refusal recorded yet is the common case
        return {}
    except (OSError, ValueError, TypeError) as exc:
        logger.warning(
            "landing backup: cannot read %s (%s); every branch will be pushed again", path, exc
        )
        return {}


def _write(path: Path, refusals: dict[str, Refusal]) -> None:
    scratch = path.with_suffix(".tmp")
    try:
        scratch.write_text(
            json.dumps({branch: asdict(r) for branch, r in sorted(refusals.items())}, indent=1),
            encoding="utf-8",
        )
        os.replace(scratch, path)
    except OSError as exc:
        logger.warning(
            "landing backup: cannot write %s (%s); a refused branch will be pushed again next pass",
            path,
            exc,
        )


def refusal_at(repo_root: Path, branch: str, tip: str) -> Refusal | None:
    """The refusal recorded for ``branch`` when it was made at ``tip``, else None."""
    path = _record_path(repo_root)
    if path is None:
        return None
    found = _read(path).get(branch)
    if found is None or found.tip != tip:
        return None
    return found if found.holds(utcnow().isoformat(timespec="seconds")) else None


def record_refusal(
    repo_root: Path, branch: str, tip: str, reason: str, *, retry_in: timedelta | None = None
) -> None:
    """Keep that the push of ``branch`` at ``tip`` was refused, and why.

    ``retry_in`` makes it hold only that long (a push that ran out of time);
    without it the tip is held until the branch moves.
    """
    path = _record_path(repo_root)
    if path is None:
        logger.warning("landing backup: %s has no git dir to record a refusal in", repo_root)
        return
    refusals = _read(path)
    now = utcnow()
    retry_after = (now + retry_in).isoformat(timespec="seconds") if retry_in else ""
    refusals[branch] = Refusal(
        tip=tip, at=now.isoformat(timespec="seconds"), reason=reason, retry_after=retry_after
    )
    _write(path, refusals)


def clear_refusal(repo_root: Path, branch: str) -> None:
    """Forget a refusal of ``branch``: it has been pushed."""
    path = _record_path(repo_root)
    if path is None:
        return
    refusals = _read(path)
    if refusals.pop(branch, None) is not None:
        _write(path, refusals)
