"""Temp checkouts that say who made them, so one whose maker died is removed.

A land verification and an integration merge each cut a checkout in a
``loregarden-<what>-<random>`` directory and delete it in a ``finally``. A
server restart in the middle never reaches the ``finally``, and nothing else
ever deleted one: on 2026-12-11 the test scratch volume held 2.4 GB of them,
the oldest a week old, while a 15 GB quota was shared by every suite on the
machine.

Age cannot tell such a directory from one still in use, and neither can the
directory alone. So its maker writes `OWNER_FILE` into it: a `ClaimIdentity`
(pid, start time, boot), the same proof the worktree reaper acts on. The sweep
removes a directory only when that file names a process `claim_is_live` reads
as GONE. A directory without the file, or whose owner cannot be read, is never
touched: other code makes ``loregarden-*`` directories, some for agents that
outlive the server on purpose.

Removing the directory is also what lets `orphaned_temp_processes` stop any
test process still running from it, so the sweep runs just before that one.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import ProcessState
from loregarden.services.orphaned_temp_processes import HOLDER_PREFIX, temp_roots
from loregarden.services.process_identity import (
    BootIdentityUnavailable,
    ClaimIdentity,
    claim_fields,
    claim_is_live,
    parse_claim,
)
from pydantic import BaseModel, ValidationError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Written into every holder `make_holder` creates.
OWNER_FILE = ".loregarden-owner.json"


def make_holder(prefix: str) -> Path:
    """A new temp directory named ``prefix…``, owned by this process.

    Never fails the work over the owner file: a holder that cannot say who made
    it is only one the sweep will not remove, so that is logged and the
    directory is still returned.
    """
    if not prefix.startswith(HOLDER_PREFIX):
        raise ValueError(f"a holder's prefix starts with {HOLDER_PREFIX!r}: {prefix!r}")
    holder = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        claim = ClaimIdentity.current()
    except BootIdentityUnavailable as exc:
        (holder / "owner.pid").write_text(str(os.getpid()), encoding="utf-8")
        logger.warning("%s has no claim identity; falling back to owner.pid: %s", holder, exc)
        return holder
    if not claim.birth:
        (holder / "owner.pid").write_text(str(os.getpid()), encoding="utf-8")
        logger.warning("%s has no process start time; falling back to owner.pid", holder)
        return holder
    (holder / OWNER_FILE).write_text(json.dumps(claim_fields(claim)), encoding="utf-8")
    return holder


#: Written by `held_holder` once it holds the holder's lock: the lock speaks
#: for this holder, so a free one means its maker is gone.
HELD_MARKER = ".loregarden-held"


@contextmanager
def held_holder(prefix: str) -> Iterator[Path]:
    """`make_holder`, plus an exclusive `flock` on the directory held until exit.

    The claim in `OWNER_FILE` answers "is the maker alive?" only for another
    process, and only once `ps` can say. The lock answers it for any process,
    this one included: the kernel drops it the moment the maker dies, however it
    dies, and a reused pid cannot hold it. A holder whose checkout is registered
    in a repository has to be told from a live one exactly, because removing a
    live verification's checkout fails its landing (lg-workflow-integrity-3252).

    `HELD_MARKER` is written after the lock is taken, so a holder carrying it
    with its lock free has no maker. The holder is not deleted here: the caller
    removes it, and a caller killed first leaves it for `holder_lock_is_free`.
    """
    holder = make_holder(prefix)
    fd = os.open(holder, os.O_RDONLY)
    try:
        # A directory nobody else knows yet, so this never waits.
        fcntl.flock(fd, fcntl.LOCK_EX)
        (holder / HELD_MARKER).touch()
        yield holder
    finally:
        os.close(fd)


def holder_lock_is_free(holder: Path) -> bool:
    """Whether ``holder`` was made by `held_holder` and its maker no longer holds it.

    False for a holder with no `HELD_MARKER` (its lock was never taken, so a free
    one says nothing) and for one whose lock is held.
    """
    if not (holder / HELD_MARKER).exists():
        return False
    try:
        fd = os.open(holder, os.O_RDONLY)
    except FileNotFoundError:  # silent-ok: the holder went while being judged; nothing to free
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:  # silent-ok: the answer, not a failure: its maker holds the lock
        return False
    finally:
        os.close(fd)
    return True


def owner_is_gone(holder: Path) -> bool:
    """Whether the claim in ``holder``'s owner file names a process that is gone.

    False when there is no claim anybody can read. Raises `BootIdentityUnavailable`
    when this boot cannot be told, as `sweep_orphaned_holders` does.
    """
    claim = _owner(holder)
    return claim is not None and claim_is_live(claim) is ProcessState.GONE


@dataclass(frozen=True)
class UnremovedHolder:
    path: str
    error: str


@dataclass
class HolderSweep:
    removed: list[str] = field(default_factory=list)
    failed: list[UnremovedHolder] = field(default_factory=list)
    #: Why the sweep did not look at all; "" when it did.
    disabled_reason: str = ""


class _OwnerFile(BaseModel):
    """`OWNER_FILE` as written: the three `claim_fields` columns."""

    claim_pid: str
    claim_birth: str
    claim_boot_id: str


def _owner(holder: Path) -> ClaimIdentity | None:
    """The claim in ``holder``'s owner file; None when it has none anybody can read."""
    try:
        text = (holder / OWNER_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:  # silent-ok: no owner file is the "never touch it" case
        return None
    except OSError as exc:
        logger.warning("Cannot read the owner of %s, so it stays: %s", holder, exc)
        return None
    try:
        owner = _OwnerFile.model_validate_json(text)
    except ValidationError as exc:
        logger.warning("The owner file of %s is not one, so it stays: %s", holder, exc)
        return None
    return parse_claim(**owner.model_dump())


def _holders(roots: frozenset[str]) -> list[Path]:
    """Every ``loregarden-*`` directory directly under a temp root, each once."""
    seen: set[Path] = set()
    found: list[Path] = []
    for root in sorted(roots):
        try:
            entries = list(Path(root).iterdir())
        except OSError as exc:
            logger.warning("Cannot list temp root %s for orphaned holders: %s", root, exc)
            continue
        for entry in entries:
            if not entry.name.startswith(HOLDER_PREFIX) or entry.is_symlink() or not entry.is_dir():
                continue
            real = entry.resolve()
            if real not in seen:
                seen.add(real)
                found.append(entry)
    return found


def _remove(holder: Path) -> list[str]:
    """Delete ``holder``; every error the deletion met, at most three."""
    errors: list[str] = []
    shutil.rmtree(holder, onerror=lambda _fn, path, info: errors.append(f"{path}: {info[1]}"))
    return errors[:3]


def sweep_orphaned_holders(
    _session: Session, *, roots: frozenset[str] | None = None
) -> HolderSweep:
    """One pass: remove every holder whose owner file names a process that is gone."""
    sweep = HolderSweep()
    if not settings.orphaned_temp_holder_sweep_enabled or settings.sandbox:
        sweep.disabled_reason = "turned off, or this server is a sandbox"
        return sweep
    for holder in _holders(temp_roots() if roots is None else roots):
        claim = _owner(holder)
        if claim is None:
            continue
        try:
            state = claim_is_live(claim)
        except BootIdentityUnavailable as exc:
            sweep.disabled_reason = f"cannot tell which boot this is: {exc}"
            logger.warning("Orphaned holder sweep skipped: %s", sweep.disabled_reason)
            return sweep
        if state is not ProcessState.GONE:
            continue
        errors = _remove(holder)
        if errors or holder.exists():
            failure = UnremovedHolder(path=str(holder), error="; ".join(errors) or "still there")
            sweep.failed.append(failure)
            logger.warning("Could not remove orphaned holder %s: %s", holder, failure.error)
            continue
        sweep.removed.append(str(holder))
        logger.warning("Removed %s: the process that made it (pid %s) is gone", holder, claim.pid)
    return sweep
