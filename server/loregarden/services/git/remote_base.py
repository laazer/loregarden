"""A workspace repository's `origin` remote, and its base branch as it stands there.

Asked by the merge queue (which lands on origin's base), the dev server following
main, the landing backup (which pushes there) and the cut of a tree's integration
branch (`landed_base`), so it lives below all of them.
"""

from __future__ import annotations

from dataclasses import dataclass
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
    got = fetch_commit(repo_root, f"refs/heads/{base_branch}", f"refs/remotes/origin/{base_branch}")
    if got.fetch_failed:
        return "", f"could not fetch {base_branch} from origin: {got.fetch_failed}"
    if got.unreadable:
        return "", f"origin has no {base_branch}: {got.unreadable}"
    return got.sha, ""


@dataclass(frozen=True)
class FetchedCommit:
    """A ref fetched from `REMOTE` into a local one, and the commit it landed on.

    The two failures are kept apart because callers word them apart: a fetch
    that never ran (the remote unreachable, the source missing) is not a fetch
    whose result names no commit.
    """

    sha: str = ""
    #: git's words when the fetch itself failed; "" when it ran.
    fetch_failed: str = ""
    #: git's words when ``into`` names no commit after the fetch.
    unreadable: str = ""


def fetch_commit(repo_root: Path, source: str, into: str) -> FetchedCommit:
    """Force-fetch ``source`` on `REMOTE` into the local ref ``into``, and read its commit."""
    fetched = run_git(
        ["fetch", "--quiet", REMOTE, f"+{source}:{into}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if fetched.returncode != 0:
        return FetchedCommit(
            fetch_failed=(fetched.stderr or fetched.stdout or "git fetch failed").strip()
        )
    tip = run_git(
        ["rev-parse", "--verify", f"{into}^{{commit}}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if tip.returncode != 0:
        return FetchedCommit(unreadable=tip.stderr.strip())
    return FetchedCommit(sha=tip.stdout.strip())
