"""The one bar at which removing a branch's ref destroys nothing.

Extracted from `branch_triage_service` so the receipt gate can read it without
importing the service that now routes its removals *through* the gate — the
import would be a cycle, and a function-local import to dodge one is banned
here.

The predicate is unchanged: a branch whose every touched file is byte-identical
between its tip and `base` has had its content land, however it landed, so the
ref is keeping nothing reachable that is not reachable without it. Commit
counts cannot answer this, because a squash gives the landed work a different
sha and the branch still reads as "ahead".
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.git_subprocess import run_git


def _git(cwd: Path, *args: str):
    return run_git(list(args), cwd=str(cwd), check=False, capture_output=True, text=True)


def branch_work_has_landed(repo_root: Path, base: str, branch: str) -> bool:
    """Whether everything `branch` changed is already in `base`.

    False on any git call that could not answer: an unprovable premise is not a
    satisfied one, and every caller here is one step from a delete.
    """
    files_proc = _git(repo_root, "diff", "--name-only", f"{base}...{branch}")
    if files_proc.returncode != 0:
        return False
    changed_files = [line for line in (files_proc.stdout or "").splitlines() if line.strip()]
    if not changed_files:
        return True

    diff_proc = _git(repo_root, "diff", "--quiet", base, branch, "--", *changed_files)
    if diff_proc.returncode not in (0, 1):
        return False
    return diff_proc.returncode == 0
