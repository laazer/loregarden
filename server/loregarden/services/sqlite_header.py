"""Is this file a SQLite database, read without opening it as one.

`sqlite3.connect(path)` CREATES the file it is pointed at, which is how the
original sandbox defect produced a zero-byte `memory.db` and then reported it
as corrupt. So both callers here — the sandbox snapshot before it opens a
destination, and the doctor check that reports which graph will fail the next
snapshot — ask the question by reading 16 bytes, exactly as
`review_kit._sniff_image` does for a screenshot.

Shared rather than duplicated because the two surfaces must agree: a graph the
doctor calls readable and the snapshot refuses would make the doctor a liar.
"""

from __future__ import annotations

from pathlib import Path

#: The magic every SQLite database file starts with, NUL terminator included.
#: The terminator matters: without it `b"SQLite format 3"` also prefixes a file
#: whose 16th byte is something else entirely.
SQLITE_HEADER = b"SQLite format 3\x00"

#: What the base `memory.db` is called where a workspace slug would go. It is a
#: graph file under the memory root like any other, and an unreadable one breaks
#: every workspace rather than one — so both callers report it, and both need
#: the same word for it.
BASE_GRAPH_LABEL = "the base graph"


def sniff_sqlite_header(path: Path) -> str:
    """``""`` when ``path`` starts with the SQLite header, else why it does not.

    A reason rather than a bool, and a reason rather than an exception: both
    callers put this string into a line a person reads, and an unreadable path
    is one of the two cases they report (`DoctorCheck.MEMORY_GRAPHS_READABLE`
    FAILs on a graph whose header is wrong *or* that cannot be read at all).
    """
    try:
        with path.open("rb") as handle:
            head = handle.read(len(SQLITE_HEADER))
    except OSError as exc:
        return (
            f"its first 16 bytes could not be read ({type(exc).__name__}: {exc}), "
            "so it is not a 'SQLite format 3' file"
        )
    if head == SQLITE_HEADER:
        return ""
    return f"its first 16 bytes are {head!r}, not 'SQLite format 3'"
