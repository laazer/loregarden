"""What a memory graph file looked like at the moment SQLite refused to open it.

Memory lookups failed 53 times between 2026-10-17 and 2026-12-09 with "file is not
a database", on files that read as healthy SQLite every time anyone looked
afterwards. The vault is in iCloud, on a nearly full disk where macOS had
evicted three quarters of its files, but nothing recorded what the file *was* at
the failing open: its size, its first bytes, whether iCloud had evicted or
compressed it, and whether a journal sat beside it. This records exactly that,
so the next failure says which.

Read-only, and it never blocks: an evicted file is reported from its metadata
alone, because reading one asks iCloud for it and waits (`path_resolve.is_evicted`).
"""

from __future__ import annotations

import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

from loregarden.services.path_resolve import is_evicted
from loregarden.services.sqlite_header import SQLITE_HEADER

#: What SQLite keeps beside a database while it writes, in each journal mode.
_SIDECARS = ("-journal", "-wal", "-shm")


def _first_bytes(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            head = handle.read(len(SQLITE_HEADER))
    except OSError as exc:
        return f"unreadable ({type(exc).__name__}: {exc})"
    if head == SQLITE_HEADER:
        return "the SQLite header"
    return repr(head)


def _sidecars(path: Path) -> str:
    found = []
    for suffix in _SIDECARS:
        sidecar = path.with_name(path.name + suffix)
        try:
            found.append(f"{sidecar.name} {sidecar.stat().st_size}B")
        except (
            FileNotFoundError
        ):  # silent-ok: an absent sidecar is the usual answer, reported by omission
            continue
        except OSError as exc:
            found.append(f"{sidecar.name} unstatable ({type(exc).__name__})")
    return ", ".join(found) or "none"


def describe_graph_file(path: Path) -> str:
    """One line: size, mtime, iCloud state, compression, first bytes, sidecars.

    Compression is APFS's `UF_COMPRESSED`, which every `com.apple.decmpfs`
    file carries; the stdlib reads no extended attributes on macOS.
    """
    try:
        info = path.stat()
    except OSError as exc:
        return f"cannot stat it ({type(exc).__name__}: {exc})"
    # `st_flags` exists only on BSD-derived systems; elsewhere nothing is compressed.
    flags = info.st_flags if sys.platform == "darwin" else 0
    evicted = is_evicted(path)
    modified = datetime.fromtimestamp(info.st_mtime, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    parts = [
        f"{info.st_size}B",
        f"modified {modified}",
        "evicted by iCloud" if evicted else "downloaded",
        "compressed" if flags & stat.UF_COMPRESSED else "not compressed",
        f"first bytes: {'not read (evicted)' if evicted else _first_bytes(path)}",
        f"sidecars: {_sidecars(path)}",
    ]
    return "; ".join(parts)
