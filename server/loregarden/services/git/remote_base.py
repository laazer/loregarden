"""A workspace repository's `origin` remote, and its base branch as it stands there.

Asked by the merge queue (which lands on origin's base), the dev server following
main, the landing backup (which pushes there) and the cut of a tree's integration
branch (`landed_base`), so it lives below all of them.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.git.git_subprocess import run_git

REMOTE = "origin"


def has_origin(repo_root: Path) -> bool:
    """Whether the repository has a remote named `REMOTE`. Raises RuntimeError when git cannot say."""
    listed = run_git(["remote"], cwd=str(repo_root), check=False, capture_output=True, text=True)
    if listed.returncode != 0:
        raise RuntimeError(
            f"git remote failed in {repo_root}: {(listed.stderr or listed.stdout).strip()}"
        )
    return REMOTE in listed.stdout.split()


def fetch_base(repo_root: Path, base_branch: str) -> tuple[str, str]:
    """The base's tip on origin, fetched now, and why not ("" when it was read)."""
    tracking = f"refs/remotes/origin/{base_branch}"
    fetched = run_git(
        ["fetch", "--quiet", "origin", f"+refs/heads/{base_branch}:{tracking}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if fetched.returncode != 0:
        reason = (fetched.stderr or fetched.stdout or "git fetch failed").strip()
        return "", f"could not fetch {base_branch} from origin: {reason}"
    tip = run_git(
        ["rev-parse", "--verify", f"{tracking}^{{commit}}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if tip.returncode != 0:
        return "", f"origin has no {base_branch}: {tip.stderr.strip()}"
    return tip.stdout.strip(), ""
