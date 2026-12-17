"""Invariant: a milestone's landed work is reachable from a remote.

`land_ticket` commits a child's work onto its milestone's `integration/<milestone>`
branch. That branch was never pushed. Measured on 2026-12-13 across the four
workspaces of the TinkerCG initiative: of 25 integration branches, 20 were
reachable from no remote ref at all, carrying up to 157 landed commits each
(`integration/lg-external-harness-463`). The five that had a remote were
nightly-canary branches at ahead=0.

It has already cost work. On 2026-12-13 a republish overwrote
`publish/integration/blob-sprite-studio-178` with a fresh squash cut from the
integration branch, and four fixes that had made blobert PR #114 green were not
in it (4251d54e, 42b90d6f, ffa9ce00, 6c861ff8). They were stranded on a local
branch and were cherry-picked back by hand. The loss was silent, because nothing
reads a local-only branch back.

The publish path is not the backup. A publish cuts a *squash* of the tree onto a
`publish/…` ref; the per-landing history — which child landed what, and the fix
commits a merge turn added — exists only on the integration branch. So a `git gc`,
a `branch -D`, a reclone or a disk failure takes every landed child of a milestone
with it, and the only trace is `landed_not_on_base` naming them forever.

**Prevention** is in `land_ticket`: a successful landing pushes its target branch
(`_back_up_target`). A push that fails does not fail the landing — the work is
committed, and refusing it would be worse — but it is logged and named in the
result, and this invariant catches whatever the push did not reach.

**Re-entry** is this pass. The repair is the push the landing should have made.
A branch whose remote tip is *not* an ancestor of the local tip is reported and
left alone: overwriting it is how the blobert fixes were lost in the first place,
and only a person can say which side is right.

**A refused push is asked once per tip.** A push runs the workspace's pre-push
suite, and a suite that fails on the branch refuses it the same way every pass.
The refusal is kept with the tip and the hook's own words
(`backup_push_record`), named in the violation, and the branch is pushed again
only once its tip moves. A push past `PUSH_TIMEOUT_SECONDS` is killed with
everything its hook started (`run_git_to_deadline`), and counts as refused. A
push that could not reach the remote at all (git's exit 128) fails before any
hook runs, costs nothing, and is retried next pass.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from loregarden.models.domain import InvariantReentry, Workspace
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.backup_push_record import clear_refusal, record_refusal, refusal_at
from loregarden.services.git.git_subprocess import DeadlineRun, run_git, run_git_to_deadline
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)

REMOTE = "origin"
#: A push of a branch carrying a milestone's whole history can be large.
PUSH_TIMEOUT_SECONDS = 600
#: git's exit status for "fatal": here, the remote could not be reached or read,
#: which happens before any hook runs.
GIT_FATAL_EXIT = 128
#: How much of a refused push's output is kept: its last lines name the check that refused.
_TAIL_LINES = 15
_TAIL_CHARS = 1500


def integration_tips(repo_root: Path) -> dict[str, str]:
    """Local `integration/*` branch → tip sha."""
    result = run_git(
        [
            "for-each-ref",
            "--format=%(refname:short) %(objectname)",
            f"refs/heads/{INTEGRATION_PREFIX}",
        ],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git for-each-ref failed in {repo_root}: {(result.stderr or result.stdout).strip()}"
        )
    tips: dict[str, str] = {}
    for line in result.stdout.splitlines():
        name, _, sha = line.rpartition(" ")
        if name:
            tips[name] = sha
    return tips


def remote_refs_containing(repo_root: Path, sha: str) -> list[str]:
    """Every remote-tracking ref that contains *sha*.

    Read from `refs/remotes`, so it answers for what this clone last fetched: a
    tip pushed by someone else and not yet fetched reads as unbacked, which is a
    push this pass will make a no-op rather than a loss.
    """
    result = run_git(
        ["for-each-ref", "--format=%(refname:short)", "--contains", sha, "refs/remotes"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git for-each-ref --contains {sha[:12]} failed in {repo_root}: "
            f"{(result.stderr or result.stdout).strip()}"
        )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def diverged_remote_tip(repo_root: Path, branch: str) -> str | None:
    """The remote tip of *branch* when it is not an ancestor of the local tip.

    `None` when there is no remote branch, or when the remote is behind and a
    plain push fast-forwards it.
    """
    remote_ref = f"{REMOTE}/{branch}"
    exists = run_git(
        ["rev-parse", "--verify", "--quiet", f"refs/remotes/{remote_ref}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if exists.returncode != 0 or not exists.stdout.strip():
        return None
    remote_sha = exists.stdout.strip()
    ancestor = run_git(
        ["merge-base", "--is-ancestor", remote_sha, branch],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if ancestor.returncode == 0:
        return None
    if ancestor.returncode != 1:
        raise RuntimeError(
            f"git merge-base --is-ancestor failed in {repo_root}: "
            f"{(ancestor.stderr or ancestor.stdout).strip()}"
        )
    return remote_sha


def _ahead_count(repo_root: Path, branch: str) -> int:
    """Commits on *branch* that no remote ref has. Zero when git cannot say."""
    result = run_git(
        ["rev-list", "--count", branch, "--not", "--remotes"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        logger.warning(
            "landing backup: cannot count %s's unbacked commits: %s",
            branch,
            (result.stderr or result.stdout).strip(),
        )
        return 0
    return int(result.stdout.strip() or 0)


def _workspace_violations(session: Session, workspace: Workspace) -> list[Violation]:
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return []
    violations: list[Violation] = []
    for branch, tip in sorted(integration_tips(repo_root).items()):
        if remote_refs_containing(repo_root, tip):
            continue
        ahead = _ahead_count(repo_root, branch)
        diverged = diverged_remote_tip(repo_root, branch)
        detail = (
            f"{workspace.slug}: {branch} carries {ahead} landed commit(s) at {tip[:12]} that no "
            f"remote ref contains. A gc, a branch -D or a reclone loses every landed child of "
            f"this milestone."
        )
        if diverged is not None:
            detail += (
                f" {REMOTE}/{branch} is at {diverged[:12]}, which the local tip does not contain: "
                f"pushing would overwrite it, so this one needs a person."
            )
        refused = refusal_at(repo_root, branch, tip)
        if refused is not None:
            detail += (
                f" Its push at this tip was refused at {refused.at}, and is not retried until the "
                f"branch moves: {refused.reason}"
            )
        violations.append(
            Violation(
                subject_id=f"{workspace.slug}:{branch}",
                ticket_id=None,
                entered_at=None,
                detail=detail,
            )
        )
    return violations


def landings_reach_a_remote(session: Session) -> list[Violation]:
    """Integration branches carrying landed work no remote ref contains. Read-only."""
    violations: list[Violation] = []
    for workspace in active_workspaces(session):
        try:
            violations.extend(_workspace_violations(session, workspace))
        except RuntimeError as exc:
            # read again next pass; one unreadable workspace must not hide the others
            logger.warning("landing backup: cannot read %s's branches: %s", workspace.slug, exc)
    return violations


def back_up_landings(session: Session, violations: Sequence[Violation]) -> int:
    """Push each unbacked integration branch. A diverged remote is left alone."""
    if not violations:
        return 0
    roots = {
        workspace.slug: resolve_workspace_root(workspace)
        for workspace in active_workspaces(session)
    }
    pushed = 0
    for violation in violations:
        slug, _, branch = violation.subject_id.partition(":")
        repo_root = roots.get(slug)
        if repo_root is None:
            logger.warning("landing backup: %s is no longer an active workspace", slug)
            continue
        try:
            if diverged_remote_tip(repo_root, branch) is not None:
                logger.warning(
                    "landing backup: %s/%s has diverged from %s; not force-pushing, a person decides",
                    slug,
                    branch,
                    REMOTE,
                )
                continue
        except RuntimeError as exc:
            logger.warning(
                "landing backup: cannot compare %s/%s with its remote: %s", slug, branch, exc
            )
            continue
        if _refused_at_its_tip(repo_root, branch):
            continue  # silent-ok: the violation names the refusal and its reason on every pass
        if push_branch(repo_root, branch):
            pushed += 1
    return pushed


def _refused_at_its_tip(repo_root: Path, branch: str) -> bool:
    tip = _local_tip(repo_root, branch)
    return tip is not None and refusal_at(repo_root, branch, tip) is not None


def _local_tip(repo_root: Path, branch: str) -> str | None:
    found = run_git(
        ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if found.returncode != 0:
        logger.warning("landing backup: %s has no local branch %s", repo_root, branch)
        return None
    return found.stdout.strip()


def _tail(output: str) -> str:
    lines = [line for line in output.strip().splitlines() if line.strip()]
    return "\n".join(lines[-_TAIL_LINES:])[-_TAIL_CHARS:]


def push_branch(repo_root: Path, branch: str) -> bool:
    """Fast-forward `origin/<branch>` to the local tip. False, loudly, on failure.

    A refusal is recorded against the tip it was made at (see the module), with
    the end of what the push printed, which is where a pre-push hook names the
    check that failed.
    """
    tip = _local_tip(repo_root, branch)
    done = run_git_to_deadline(
        ["push", REMOTE, f"refs/heads/{branch}:refs/heads/{branch}"],
        cwd=repo_root,
        timeout=PUSH_TIMEOUT_SECONDS,
    )
    if done.returncode == 0:
        clear_refusal(repo_root, branch)
        logger.info("landing backup: %s is backed up on %s", branch, REMOTE)
        return True
    reason = _refusal_reason(done)
    logger.warning("landing backup: could not push %s from %s: %s", branch, repo_root, reason)
    if done.returncode != GIT_FATAL_EXIT and tip is not None:
        record_refusal(repo_root, branch, tip, reason)
    return False


def _refusal_reason(done: DeadlineRun) -> str:
    tail = _tail(done.output) or "(it printed nothing)"
    if done.returncode is None:
        return (
            f"timed out after {PUSH_TIMEOUT_SECONDS}s; the push and everything its hook "
            f"started were stopped. Last output:\n{tail}"
        )
    return f"git exited {done.returncode}:\n{tail}"


LANDINGS_REACH_A_REMOTE = Invariant(
    name="landings_reach_a_remote",
    ticket="lg-carry-product-3294",
    statement="every integration branch carrying landed work is reachable from a remote ref",
    detect=landings_reach_a_remote,
    repair=back_up_landings,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "a landing's own backup push can fail on a network or an auth error, and the landing is "
        "not refused for it; this pass is what carries the branch to the remote afterwards"
    ),
    since=date(2026, 12, 15),
)
