"""The one rule that decides whether this brief may open a path at all.

A ticket's text is untrusted input. `services/github_issue_sync.py` writes
`ticket.description` verbatim from a GitHub issue body, and `candidates._PATH`
admits `.` and `/` — so `../../.ssh/id_rsa.py` and `/etc/secret.py` are both
well-formed backticked path candidates, and every reader in this package turns a
candidate into a file by joining it onto `repo_root`.

`pathlib` makes that join unsafe in two different ways, and neither is visible
at the call site:

- `Path("/repo") / "/etc/passwd"` is `Path("/etc/passwd")`. An ABSOLUTE operand
  discards the left-hand side entirely, so `repo_root` stops participating.
- `Path("/repo") / "../../etc/passwd"` walks out of the checkout on the way.

So containment lives here, in one function, rather than as a check repeated at
each of the three doors (`brief._resolve`'s `is_file`,
`brief._unconfirmed_because`'s `read_text`, and `excerpts.allocate`'s
`read_text`). Three copies of a security rule is three chances for the next
reader to be added without one.

`resolve()` rather than a string comparison on purpose: a symlink that sits
INSIDE the checkout and points outside it passes any textual test, and the
symbol map's own rows reach `excerpts.allocate` through a different door than
ticket text does.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def inside(repo_root: Path, path: str) -> Path | None:
    """*path* resolved under *repo_root*, or None when it escapes the checkout.

    None is the refusal, and it is logged at `warning`: a path that escapes is
    either a mistake in a ticket or an attempt to read this machine through the
    implementer's prompt, and neither should pass silently.
    """
    try:
        resolved = (repo_root / path).resolve()
        root = repo_root.resolve()
    except OSError as exc:
        logger.warning("Verified locations could not resolve %r under %s: %s", path, repo_root, exc)
        return None
    if not resolved.is_relative_to(root):
        logger.warning(
            "Verified locations refused %r: it resolves to %s, outside the checkout at %s",
            path,
            resolved,
            root,
        )
        return None
    return resolved
