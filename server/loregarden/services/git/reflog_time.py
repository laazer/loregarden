"""When a reflog last recorded a move, read from its entries and never from the file's own time.

`git gc` runs `git reflog expire --all`, which rewrites the log of every branch
and every linked worktree in one go. The entries keep their dates and the files
all get a new one, so a log's mtime says when git last tidied it. On 2026-12-24
one gc made 67 loregarden worktrees read as touched that minute, some of them
untouched for nine days.
"""

from __future__ import annotations

import re
from pathlib import Path

#: `<old> <new> <name> <<email>> <unix time> <zone>`, before the tab and message.
_ENTRY_TIME = re.compile(r"> (\d+) [+-]\d{4}$")


def last_entry_time(log: Path) -> float | None:
    """The newest entry's time; None when every entry has expired.

    Raises `OSError` when the log cannot be read (`FileNotFoundError` when git
    keeps none) and `ValueError` when its last line is not a reflog entry:
    neither says the ref has been still.
    """
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        return None
    found = _ENTRY_TIME.search(lines[-1].partition("\t")[0])
    if found is None:
        raise ValueError(f"{log} does not end in a reflog entry")
    return float(found.group(1))
