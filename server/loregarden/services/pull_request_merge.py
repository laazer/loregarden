"""Merge a ticket's pull request once GitHub says it can ship, then clean up after it.

The PR tab's "Merge and clean up". Merging by hand here has two traps
(recorded the hard way): `gh pr merge --delete-branch` merges and then fails on
the local half, because another worktree holds `main`, and reads as if nothing
merged; and squash merges leave the branch looking unmerged to git, so it
lingers. This merges with a squash pinned to the head commit the operator was
shown, confirms the merge with GitHub, then removes the branch's worktrees,
the local branch and the remote branch itself, one recorded step at a time.

A cleanup step that cannot finish is reported as a failed step and the rest
still run; the merge itself is never reported as done unless GitHub says so.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path

from loregarden.models.domain import (
    PullRequestLookup,
    RemovalOutcome,
    Ticket,
    Workspace,
)
from loregarden.services.branch_triage_service import (
    delete_branch,
    remove_branch_worktree,
    worktree_paths_for_branch,
)
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_gh
from loregarden.services.publish_ref import branch_for_pr_head
from loregarden.services.tickets.ticket_pull_request import PullRequestStatus, ticket_pull_request
from loregarden.services.workspace_paths import resolve_workspace_root
from pydantic import BaseModel
from sqlmodel import Session

logger = logging.getLogger(__name__)

GH_MERGE_TIMEOUT_SECONDS = 120

#: How `gh` words a call GitHub never judged: a 5xx, its own "error connecting
#: to", or Go's `url.Error` (`Post "https://…": EOF`), which wraps every request
#: that got no response at all. A refusal arrives as a 4xx or a GraphQL error.
_UNANSWERED = re.compile(
    r"\bHTTP 5\d\d\b"
    r"|\b5\d\d (?:Internal Server Error|Bad Gateway|Service Unavailable|Gateway Time-?out)\b"
    r"|\berror connecting to \S"
    r'|\b(?:Get|Post|Put|Patch) "https?://[^"]+": ',
    re.IGNORECASE,
)


class MergeRefused(ValueError):
    """The PR is not in a state to merge: nothing was attempted."""


class MergeFailed(RuntimeError):
    """GitHub was asked to merge and did not, or would not say that it had."""

    #: False when GitHub never judged the PR, so asking again may well succeed.
    judged = True


class MergeUnanswered(MergeFailed):
    """GitHub errored or could not be reached, so nothing about the PR was judged."""

    judged = False


def merge_failure(detail: str) -> MergeFailed:
    """The failure ``detail`` describes: `MergeUnanswered` for a 5xx or a lost connection."""
    if _UNANSWERED.search(detail):
        return MergeUnanswered(detail)
    return MergeFailed(detail)


class MergeStep(BaseModel):
    step: str
    ok: bool
    detail: str


class MergeAndCleanUp(BaseModel):
    number: int
    merge_commit: str
    steps: list[MergeStep]


def merge_and_clean_up(
    session: Session, ticket: Ticket, workspace: Workspace, *, number: int, head_sha: str
) -> MergeAndCleanUp:
    """Squash-merge PR ``number`` at ``head_sha``, then remove its branch everywhere."""
    pr = _mergeable(session, ticket, workspace, number=number, head_sha=head_sha)
    repo_root = resolve_workspace_root(workspace)
    merge_commit = squash_merge(repo_root, pr.number, pr.head_sha)
    logger.info("Merged PR #%s for %s as %s", pr.number, ticket.external_id, merge_commit[:12])

    base = base_branch(workspace)
    steps: list[MergeStep] = []
    # The PR's head is the remote name; a tree's is ``publish/<branch>``, and
    # what is checked out and held locally is the branch it publishes.
    branch = branch_for_pr_head(pr.head)
    if branch in (base, pr.base):
        steps.append(MergeStep(step="branch", ok=False, detail=f"{branch} is a base; kept"))
        return MergeAndCleanUp(number=pr.number, merge_commit=merge_commit, steps=steps)
    steps.extend(_remove_worktrees(session, workspace, repo_root, branch))
    steps.append(_delete_local_branch(session, workspace, branch))
    steps.append(_delete_remote_branch(repo_root, pr.head))
    for step in steps:
        if not step.ok:
            logger.warning("Cleanup after PR #%s: %s: %s", pr.number, step.step, step.detail)
    return MergeAndCleanUp(number=pr.number, merge_commit=merge_commit, steps=steps)


def _mergeable(
    session: Session, ticket: Ticket, workspace: Workspace, *, number: int, head_sha: str
) -> PullRequestStatus:
    current = ticket_pull_request(session, ticket, workspace)
    pr = current.pull_request
    if current.lookup is PullRequestLookup.FAILED:
        raise MergeRefused(f"Could not ask GitHub about the PR first: {current.error}")
    if pr is None or pr.number != number:
        raise MergeRefused(f"#{number} is no longer this ticket's pull request; refresh the tab")
    if current.is_tree_pull_request:
        raise MergeRefused(
            f"#{number} is the pull request for {current.branch}, this ticket's tree; "
            "it merges when that tree's root completes, not from here."
        )
    if pr.head_sha != head_sha:
        raise MergeRefused(
            f"#{number} has new commits since you looked; refresh and check them before merging"
        )
    if not pr.mergeable_now:
        raise MergeRefused(
            f"GitHub says #{number} cannot merge yet (checks, review, signatures or conflicts)"
        )
    return pr


def squash_merge(repo_root: Path, number: int, head_sha: str) -> str:
    """Squash-merge PR ``number`` pinned to ``head_sha``; GitHub's merge commit oid.

    Raises `MergeFailed` unless GitHub itself then reports the PR merged, as
    `MergeUnanswered` when GitHub never judged the call. The
    merge queue lands through this too, so the queue and the PR tab cannot
    disagree about what "merged" means.
    """
    args = ["pr", "merge", str(number), "--squash", "--match-head-commit", head_sha]
    try:
        proc = run_gh(args, cwd=repo_root, timeout=GH_MERGE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise MergeUnanswered(f"gh pr merge got no answer: {exc}") from exc
    except OSError as exc:
        raise MergeFailed(f"gh pr merge did not run: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise merge_failure(detail or f"gh pr merge exited {proc.returncode}")

    # `gh pr merge` prints little and has reported success for work it had not
    # finished; GitHub's own state is the answer.
    view = run_gh(
        ["pr", "view", str(number), "--json", "state,mergeCommit"],
        cwd=repo_root,
        timeout=30,
    )
    if view.returncode != 0:
        raise merge_failure(f"merged, but could not confirm it: {(view.stderr or '').strip()}")
    payload = json.loads(view.stdout or "{}")
    if payload.get("state") != "MERGED":  # py-org: allow-string
        raise MergeFailed(f"gh reported success but #{number} is {payload.get('state')!r}")
    return (payload.get("mergeCommit") or {}).get("oid", "")


def _remove_worktrees(
    session: Session, workspace: Workspace, repo_root: Path, branch: str
) -> list[MergeStep]:
    """Remove each of the branch's checkouts through the receipt gate.

    The dirtiness probe that used to live here is gone
    (lg-external-harness-1026 AC14): it asked `git status --porcelain` without
    asking about untracked files, so a tree holding only those — the majority
    of what an agent produces before its first commit — read as clean and was
    removed. One probe, inside the gate, which also asks the questions this one
    never did: is there a receipt, does anything still claim the tree.

    The row update is the gate's too. Stamping it here as well made this a
    second writer of the same fact, and the two disagreed exactly when the
    removal failed.
    """
    steps: list[MergeStep] = []
    primary = str(repo_root.resolve())
    for path in worktree_paths_for_branch(repo_root, branch):
        step = f"worktree {path}"
        if path == primary:
            steps.append(
                MergeStep(
                    step=step,
                    ok=False,
                    detail=f"the primary checkout is on {branch}; switch it to the base by hand",
                )
            )
            continue
        try:
            removal = remove_branch_worktree(session, workspace, branch, path)
        except ValueError as exc:
            steps.append(MergeStep(step=step, ok=False, detail=str(exc)))
            continue
        if removal.outcome is not RemovalOutcome.DELETED:
            steps.append(MergeStep(step=step, ok=False, detail=removal.detail))
            continue
        steps.append(MergeStep(step=step, ok=True, detail="removed"))
    return steps


def _delete_local_branch(session: Session, workspace: Workspace, branch: str) -> MergeStep:
    # -D, not -d: a squash merge leaves the branch's own commits off the base.
    try:
        report = delete_branch(session, workspace, branch, force=True)
    except ValueError as exc:
        return MergeStep(step="local branch", ok=False, detail=str(exc))
    return MergeStep(
        step="local branch",
        ok=True,
        detail="deleted" if report.deleted else "already gone",
    )


def _delete_remote_branch(repo_root: Path, branch: str) -> MergeStep:
    # Through the API rather than `git push --delete`, which would run this
    # repository's whole pre-push suite to delete a ref.
    try:
        proc = run_gh(
            ["api", "-X", "DELETE", f"repos/{{owner}}/{{repo}}/git/refs/heads/{branch}"],
            cwd=repo_root,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return MergeStep(step="remote branch", ok=False, detail=f"gh did not run: {exc}")
    if proc.returncode == 0:
        return MergeStep(step="remote branch", ok=True, detail="deleted")
    detail = (proc.stderr or proc.stdout or "").strip()
    if "Reference does not exist" in detail:
        return MergeStep(step="remote branch", ok=True, detail="already gone")
    return MergeStep(step="remote branch", ok=False, detail=detail or "gh api DELETE failed")
