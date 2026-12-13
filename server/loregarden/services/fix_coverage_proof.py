"""The "PR fix coverage" check, run as a verification command against a candidate tree.

A bug's fix coverage names an invariant and a prevention test, and the spec
stage records them before either is written (`services.fix_coverage`), so the
names are only claims until something reads the tree that holds the work. That
was the PR check alone, in CI, once the tree was published and queued:
lg-milestone-that-3250's record named `stale_ticket_checkouts` while the
invariant it registered is `checkouts_follow_their_branch`, and the tree's PR
(#1326) failed its merge-queue run on it after every ticket in it was done.

So the verification that already runs a landing's and a publish's candidate
(`land_verification`) runs the check too, against the candidate's own copy of
the script, the same file CI runs. A finding is then a FAILED verdict the
ticket's repair turn can take, on the landing that introduced it.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

#: The check, relative to a checkout root, as `.github/workflows` runs it.
CHECK_SCRIPT = Path(".github") / "scripts" / "pr_fix_coverage_check.py"

#: The body file the command reads, written into the verification's own holder.
BODY_FILE = "fix-coverage-body.md"


def coverage_check_command(tree: Path, scratch: Path, *, title: str, body: str) -> str:
    """The check over ``tree`` as one verify command, or "" when there is nothing to prove.

    Nothing to prove is a body with no fix-coverage section in it (no bug, or a
    title the check would not read as a fix), or a tree with no copy of the
    script: a workspace that is not loregarden has no such check, and running
    none there is its configuration, not a failure.
    """
    if not body.strip() or not (tree / CHECK_SCRIPT).is_file():
        return ""
    body_file = scratch / BODY_FILE
    body_file.write_text(body, encoding="utf-8")
    return shlex.join(
        [
            sys.executable,
            str(CHECK_SCRIPT),
            "--title",
            title,
            "--body",
            str(body_file),
            "--root",
            ".",
        ]
    )
