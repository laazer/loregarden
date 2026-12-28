"""Disjointness key over one shared instruction/config file using flock.

Lock files live under `<git-common-dir>/loregarden-write-locks/<sha256>.lock`
and are never unlinked after release (avoiding the unlink-before-flock race).
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain.enums import utcnow
from loregarden.services.git.git_subprocess import run_git
from pydantic import BaseModel, ValidationError


class _LockHolderRecord(BaseModel):
    holder: str
    pid: int
    acquired_at: str


@dataclass(frozen=True)
class SharedFileKey:
    key: str
    path: Path


class SharedFileBusy(RuntimeError):
    """Raised when another holder currently owns the disjointness key."""

    def __init__(self, *, key: str, path: Path, holder: str) -> None:
        self.key = key
        self.path = path
        self.holder = holder
        super().__init__(f"Shared file lock busy for {path} (key={key}, holder={holder})")


class SharedFileUnavailable(RuntimeError):
    """Raised when the lock cannot be acquired (not a git checkout or flock unsupported)."""


def _git_common_dir(start_dir: Path) -> Path:
    if not start_dir.is_dir():
        raise SharedFileUnavailable(
            f"Cannot lock shared file: parent directory does not exist ({start_dir})"
        )
    result = run_git(
        ["rev-parse", "--git-common-dir"],
        cwd=start_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        detail = (result.stderr or "").strip() or f"exit {result.returncode}"
        raise SharedFileUnavailable(
            f"Cannot lock shared file outside a git checkout ({start_dir}): {detail}"
        )
    common = Path(result.stdout.strip())
    if not common.is_absolute():
        common = (start_dir / common).resolve()
    return common


def _read_holder(lock_file: Path) -> str:
    try:
        record = _LockHolderRecord.model_validate_json(lock_file.read_text(encoding="utf-8"))
        if record.holder.strip():
            return record.holder
    except (OSError, ValidationError, ValueError):
        # silent-ok: lock file may be mid-write or empty; degrading to 'unknown'
        # still surfaces the busy error with key and path intact.
        pass
    return "unknown"


@contextmanager
def hold_shared_file(path: Path, *, holder: str) -> Iterator[SharedFileKey]:
    """Acquire an exclusive non-blocking flock for `path`, yielding its `SharedFileKey`."""
    real = Path(os.path.realpath(path))
    key = hashlib.sha256(str(real).encode("utf-8")).hexdigest()
    common_dir = _git_common_dir(real.parent)
    lock_dir = common_dir / "loregarden-write-locks"
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SharedFileUnavailable(f"Cannot create lock directory {lock_dir}: {exc}") from exc

    lock_file = lock_dir / f"{key}.lock"
    try:
        fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise SharedFileUnavailable(f"Cannot open lock file {lock_file}: {exc}") from exc

    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                current_holder = _read_holder(lock_file)
                raise SharedFileBusy(key=key, path=real, holder=current_holder) from exc
            raise SharedFileUnavailable(f"flock unavailable for {real}: {exc}") from exc

        payload = (
            _LockHolderRecord(
                holder=holder,
                pid=os.getpid(),
                acquired_at=utcnow().isoformat(),
            )
            .model_dump_json()
            .encode("utf-8")
        )
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, payload)

        try:
            yield SharedFileKey(key=key, path=real)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                # silent-ok: closing the fd below also releases the flock.
                pass
    finally:
        os.close(fd)
