"""Filesystem path helpers — tilde expansion, repo-relative paths, iCloud detection."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ICLOUD_DRIVE_CONTAINER = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs"
MOBILE_DOCUMENTS_CONTAINER = Path.home() / "Library/Mobile Documents"
OBSIDIAN_ICLOUD_CONTAINER = MOBILE_DOCUMENTS_CONTAINER / "iCloud~md~obsidian"
#: `SF_DATALESS` from macOS <sys/stat.h>; the `stat` module only exports it from 3.13.
SF_DATALESS = 0x40000000


def unescape_shell_path(raw: str) -> str:
    """Undo shell-style escapes in pasted paths (e.g. ``Mobile\\ Documents``)."""
    return re.sub(r"\\(.)", r"\1", raw.strip())


def expand_path(raw: str | Path, *, repo_root: Path | None = None) -> Path:
    text = unescape_shell_path(str(raw))
    if not text:
        raise ValueError("path is required")
    path = Path(os.path.expanduser(text))
    if not path.is_absolute() and repo_root is not None:
        path = repo_root / path
    return path.resolve(strict=False)


def detect_mobile_documents_root() -> Path | None:
    if MOBILE_DOCUMENTS_CONTAINER.is_dir():
        return MOBILE_DOCUMENTS_CONTAINER.resolve()
    return None


def detect_icloud_root() -> Path | None:
    if ICLOUD_DRIVE_CONTAINER.is_dir():
        return ICLOUD_DRIVE_CONTAINER.resolve()
    return None


def detect_obsidian_icloud_dir() -> Path | None:
    if OBSIDIAN_ICLOUD_CONTAINER.is_dir():
        return OBSIDIAN_ICLOUD_CONTAINER.resolve()
    return None


def detect_obsidian_documents_dir() -> Path | None:
    docs = OBSIDIAN_ICLOUD_CONTAINER / "Documents"
    if docs.is_dir():
        return docs.resolve()
    return None


def resolve_icloud_root(override: str = "") -> Path | None:
    text = override.strip()
    if text:
        path = expand_path(text)
        return path if path.is_dir() else None
    return detect_icloud_root()


def is_under_icloud(path: Path, icloud_root: Path | None = None) -> bool:
    root = icloud_root or detect_icloud_root()
    if not root:
        return False
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        # silent-ok: relative_to raises ValueError to mean "not under root", which
        # is this predicate's answer, not a failure
        return False


def is_evicted(path: Path) -> bool:
    """Whether the file's contents are not on this machine: iCloud evicted them.

    The metadata stays local, so this answers without fetching anything. A
    read does not: opening an evicted file asks iCloud for it and blocks until
    it arrives, which a scan over a vault iCloud has optimised away turns into
    a request that never returns. Only macOS marks files this way.
    """
    if sys.platform != "darwin":
        return False
    return bool(path.stat().st_flags & SF_DATALESS)


def resolve_sqlite_path(database_url: str, repo_root: Path) -> Path:
    if not database_url.startswith("sqlite:///"):
        raise ValueError(f"expected sqlite URL, got: {database_url}")
    raw = database_url.removeprefix("sqlite:///")
    return expand_path(raw, repo_root=repo_root)


def sqlite_url_for_path(db_path: Path) -> str:
    return f"sqlite:///{db_path.resolve()}"


def file_id(path: Path) -> tuple[int, int] | None:
    """`(st_dev, st_ino)` — the filesystem's own answer to "which file is this?".

    `None` where the path cannot be stat'd, which here is not a failure but a
    distinct answer the one caller handles explicitly: a path with no inode yet
    has no identity to compare, so `collides` falls back to its resolved
    strings. That fallback is required behaviour, not a degradation — a `--into`
    the operator has not created and a `LOREGARDEN_DATABASE_URL` naming a file
    that does not exist yet must both still be refusable.
    """
    try:
        info = path.stat()
    except OSError:  # silent-ok: no inode is an answer, not an error — `collides` compares resolved strings instead, which is the required behaviour for a path that does not exist yet
        return None
    return (info.st_dev, info.st_ino)


def collides(source: Path, target: Path) -> tuple[Path, Path] | None:
    """The ONE comparison: is `target` the live `source` itself?

    Every destructive site in `sandbox_snapshot` and `review_kit` replaces or
    clears its target before reading its source, and each of them can be handed
    a target that IS the source — so the comparison is asked in four places
    (the `take_snapshot` precheck, the `_clear` sites in `_copy_database` and
    `_backup`, and `snapshot_captures`) and implemented once, here, in the one
    module all of them can import. `cli.mcp_tools.refuse_primary_checkout_write`
    asks it for the same reason: "is this write's target the live database?" is
    the same question as "is this delete's target the live database?", and a
    case-variant spelling defeats a string comparison of either. Written twice it drifts, and the second copy
    is the one that gets the message wrong.

    It answers identity ONLY. `snapshot_captures` legitimately refuses a nested
    target as well, and keeps its own two-way `is_relative_to` check for that:
    widening this helper to containment would make the database and memory
    refusals' pinned wording ("the same file", "the same directory") false.

    IDENTITY, not path strings. `Path.resolve()` normalizes symlinks, `..` and
    relative segments but does NOT fold case, and APFS/HFS+ — the filesystem
    this control plane develops and runs on — does. So `<root>/DATA` and
    `<root>/data` are one directory with one inode while their resolved strings
    differ, and a string comparison never fires: `--into <live>/DATA` is a
    one-character typo that deleted the live database outright, and on the
    memory half deleted both live graphs while the run still exited 0.
    Comparing `(st_dev, st_ino)` is one condition rather than an enumeration of
    the ways two names can reach one file, so it also closes a hardlinked
    target inside `--into`.

    Where either path has no inode yet, the fallback is resolved-string
    equality — see `file_id`. `resolve()` keeps its default `strict=False`, so
    a path that does not exist is compared rather than raising
    `FileNotFoundError` from inside the guard.

    Returns the resolved `(source, target)` pair on a collision, `None`
    otherwise. A PAIR because a case-variant collision is the first one where
    the two genuinely render as different strings, and both refusal lines name
    the live path and the typed one separately.
    """
    resolved_source = source.resolve()
    resolved_target = target.resolve()
    source_id = file_id(resolved_source)
    target_id = file_id(resolved_target)
    if source_id is None or target_id is None:
        same = resolved_source == resolved_target
    else:
        same = source_id == target_id
    return (resolved_source, resolved_target) if same else None
