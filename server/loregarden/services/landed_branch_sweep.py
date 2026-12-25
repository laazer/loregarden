"""Removing local branches nothing tracks, once their work has landed, on a timer.

`finished_ticket_branches` deletes a branch a ticket's worktree row records and
`chat_branch_sweep` one a chat thread's row records. A branch made by a person
or a session (`fix/…`, `claude/…`, `worktree-agent-…`) has no row, so nothing
ever looked at it, and `worktree_sweep` adds to them: it removes the checkout
and keeps the branch. A cleanup on 2026-12-24 deleted 281 landed branches by
hand across four repositories; 270 of them had no row.

A branch goes only when all of this holds:

- no worktree row in any state names it, so the sweeps above keep their own;
- no checkout is on it, the main one included;
- it is not the base, `main` or `master`, nor under `integration/`, `publish/`
  or `backup/`;
- every file it changed is in the base (`branch_work_has_landed`);
- neither its reflog nor its last commit is newer than
  `landed_branch_sweep_idle_hours`. A branch cut a minute ago holds nothing its
  base lacks, so without this it would read as landed;
- no open pull request is on it. GitHub is asked only once something else has
  qualified, and a repository whose answer is missing keeps every branch.

Only the local ref goes, through `branch_triage_service.delete_branch`, the one
owner of that. Each deletion is a warning in the server log with the commit, so
`git branch <name> <commit>` brings it back while git still has the objects.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import Workspace, Worktree
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.branch_landed import branch_work_has_landed
from loregarden.services.branch_triage_service import delete_branch
from loregarden.services.ci_checks import list_open_pull_requests
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.reflog_time import last_entry_time
from loregarden.services.github_pr_listing import GitHubReadError, PrListingState
from loregarden.services.publish_ref import INTEGRATION_PREFIX, PUBLISH_PREFIX
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

_HEADS = "refs/heads/"
_KEPT_PREFIXES = (INTEGRATION_PREFIX, PUBLISH_PREFIX, "backup/")
_KEPT_NAMES = frozenset({"main", "master"})


@dataclass(frozen=True)
class _Branch:
    name: str
    sha: str
    committed_at: float


@dataclass
class BranchSweepReport:
    """What one pass deleted, and what it could not, as `workspace:branch`."""

    deleted: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    #: Workspaces left alone because git or GitHub could not be read.
    unreadable: list[str] = field(default_factory=list)


def _git_lines(repo_root: Path, *args: str) -> list[str] | None:
    result = run_git(
        list(args), cwd=str(repo_root), check=False, capture_output=True, text=True, timeout=30
    )
    if result.returncode != 0:
        logger.warning(
            "git %s failed in %s: %s", " ".join(args), repo_root, (result.stderr or "").strip()
        )
        return None
    return result.stdout.splitlines()


def _untracked_branches(session: Session, repo_root: Path, base: str) -> list[_Branch] | None:
    """Local branches with no row, no checkout and no protected name; None when git failed."""
    refs = _git_lines(
        repo_root,
        "for-each-ref",
        "--format=%(objectname) %(committerdate:unix) %(refname)",
        _HEADS,
    )
    trees = _git_lines(repo_root, "worktree", "list", "--porcelain")
    if refs is None or trees is None:
        return None
    prefix = f"branch {_HEADS}"
    checked_out = {line.removeprefix(prefix) for line in trees if line.startswith(prefix)}
    skip = checked_out | set(session.exec(select(Worktree.branch)).all()) | _KEPT_NAMES | {base}
    found = []
    for line in refs:
        sha, committed_at, ref = line.split(" ", 2)
        name = ref.removeprefix(_HEADS)
        if name not in skip and not name.startswith(_KEPT_PREFIXES):
            found.append(_Branch(name, sha, float(committed_at)))
    return found


def _is_idle(log_dir: Path, branch: _Branch, before: float) -> bool:
    """Whether the branch last moved, and was last committed to, before `before`."""
    try:
        moved = last_entry_time(log_dir / branch.name)
    except (OSError, ValueError) as exc:
        logger.warning("Keeping branch %s: its reflog says nothing (%s)", branch.name, exc)
        return False
    return max(branch.committed_at, moved or 0.0) < before


def _open_pr_branches(repo_root: Path) -> set[str] | None:
    """Every branch an open pull request is on; None when GitHub did not say.

    A repository with no remote has no pull requests, and asking would fail.
    """
    remotes = _git_lines(repo_root, "remote")
    if remotes is None:
        return None
    if not remotes:
        return set()
    try:
        listing = list_open_pull_requests(repo_root)
    except GitHubReadError as exc:
        logger.warning("Could not list open pull requests of %s: %s", repo_root, exc)
        return None
    if listing.state is not PrListingState.COMPLETE:
        logger.warning("GitHub listed only some open pull requests of %s", repo_root)
        return None
    return {name for pr in listing.pull_requests for name in (pr.head, pr.branch)}


def _landed_and_idle(session: Session, workspace: Workspace, before: float) -> list[_Branch] | None:
    """The branches one workspace can lose; None when something could not be read."""
    repo_root = resolve_workspace_root(workspace)
    base = base_branch(workspace)
    common = _git_lines(repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    branches = _untracked_branches(session, repo_root, base)
    if not common or branches is None:
        return None
    log_dir = Path(common[0]) / "logs" / "refs" / "heads"
    # The remote's copy where there is one: a primary checkout parked on another
    # branch leaves its local base behind, and landed work would read as unlanded.
    remote_base = f"refs/remotes/origin/{base}"
    listed = _git_lines(repo_root, "for-each-ref", "--format=%(refname)", remote_base)
    if listed is None:
        return None
    base_ref = remote_base if remote_base in listed else f"{_HEADS}{base}"
    found = [
        branch
        for branch in branches
        if _is_idle(log_dir, branch, before)
        and branch_work_has_landed(repo_root, base_ref, f"{_HEADS}{branch.name}")
    ]
    if not found:
        return []
    in_review = _open_pr_branches(repo_root)
    if in_review is None:
        return None
    return [branch for branch in found if branch.name not in in_review]


def sweep_landed_branches(
    session: Session, *, now: float | None = None, idle_hours: float | None = None
) -> BranchSweepReport:
    """Delete every untracked, idle local branch whose work is already in its base."""
    now = time.time() if now is None else now
    idle_hours = settings.landed_branch_sweep_idle_hours if idle_hours is None else idle_hours
    report = BranchSweepReport()
    for workspace in active_workspaces(session):
        if not (resolve_workspace_root(workspace) / ".git").exists():
            continue
        branches = _landed_and_idle(session, workspace, now - idle_hours * 3600)
        if branches is None:
            logger.warning("Landed branch sweep kept every branch of %s", workspace.slug)
            report.unreadable.append(workspace.slug)
            continue
        for branch in branches:
            label = f"{workspace.slug}:{branch.name}"
            try:
                outcome = delete_branch(session, workspace, branch.name, force=True)
                why = "" if outcome.deleted else outcome.detail or outcome.outcome.value
            except ValueError as refused:
                why = str(refused)
            if why:
                logger.warning("Could not delete landed branch %s: %s", label, why)
                report.failed.append(label)
                continue
            logger.warning("Deleted landed branch %s (was %s)", label, branch.sha)
            report.deleted.append(label)
    return report
