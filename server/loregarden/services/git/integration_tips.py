"""Every local integration branch and the commit it points at, read in one git call.

The landing backup, the unpublished-tree check, the branch-health sweep and the
waiting-tree check each enumerate the trees this way; the health sweeps also
want the base's tip from the same read, so the two can be compared at one
instant rather than across two git calls.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.git.git_subprocess import run_git
from loregarden.services.publish_ref import INTEGRATION_PREFIX


def integration_tips(repo_root: Path, base: str = "") -> dict[str, str]:
    """Local `integration/*` branch → tip sha, plus ``base`` → its tip when ``base`` is named.

    Raises RuntimeError when git cannot list the refs: an empty answer would
    read as "no trees", which every caller acts on.
    """
    also = [f"refs/heads/{base}"] if base else []
    result = run_git(
        [
            "for-each-ref",
            "--format=%(refname:short) %(objectname)",
            f"refs/heads/{INTEGRATION_PREFIX}",
            *also,
        ],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git for-each-ref failed in {repo_root}: "
            f"{(result.stderr or result.stdout or '').strip()}"
        )
    tips: dict[str, str] = {}
    for line in result.stdout.splitlines():
        name, _, sha = line.rpartition(" ")
        if name:
            tips[name] = sha
    return tips
