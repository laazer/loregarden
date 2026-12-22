"""The file a nightly canary asks its ticket to change, and whether git can see it.

The marker sat in `.loregarden/`, which loregarden's own repository ignores on
purpose (local state; only `review.yaml` and `instances.yaml` are committed)
and blobert ignored whole. A canary there passed only on nights its agent
force-added the file, and failed as "missing diff" on the nights it did not
(blobert, 2026-12-10 and 2026-12-16). The marker now sits at the repository
root, where a canary branch, which never lands, can carry it, and a canary asks
before it queues whether any rule still ignores it.

Shared by `nightly_canary` (which refuses to queue) and `canary_findings` (the
doctor, which warns before the night), so it imports neither.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.git.git_ignore_rules import ignoring_rule

#: Where the canary's one criterion asks for a change, relative to the repo root.
CANARY_FILE = "loregarden-canary.txt"


def marker_ignored(repo_root: Path) -> str | None:
    """Why the marker cannot reach a canary branch in ``repo_root``, or None when it can.

    Raises ValueError when git could not say.
    """
    rule = ignoring_rule(repo_root, CANARY_FILE)
    if rule is None:
        return None
    return (
        f"`{CANARY_FILE}` is ignored by {rule}, so the change the canary asks for can never "
        "reach its branch."
    )


#: What a person does about `marker_ignored`.
MARKER_FIX = f"Re-include it: add `!{CANARY_FILE}` after that rule, or remove the rule."
