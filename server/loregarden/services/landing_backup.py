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
only once its tip moves. The reason leads with the checks that failed
(`push_refusal_reason`). A push past its deadline is killed with everything its
hook started (`run_git_to_deadline`). It counts as refused only when a check had
already failed: one stopped before that is unfinished, not refused, and is asked
again after `UNFINISHED_RETRY` (the first six live refusals, 2026-12-17, were
all timeouts, and a suite that waits long in the capacity line could otherwise
never back a passing branch up). The repair's pushes get
`BACKUP_PUSH_TIMEOUT_SECONDS`; a landing's own push keeps `PUSH_TIMEOUT_SECONDS`.
A push that could not reach the remote at all (git's exit 128) fails before any
hook runs, costs nothing, and is retried next pass.

**A pass spends at most `PASS_PUSH_BUDGET_SECONDS` pushing.** The pushes run in
the reconciliation pass, one after another, and each may take up to
`BACKUP_PUSH_TIMEOUT_SECONDS`: before the budget, one pass held every other repair up
for an hour or more behind a suite waiting in the capacity line. A push is not
started past the budget; the branches left are pushed by the next pass, and the
refusal record keeps the same ones from coming first every time.

**A diverged branch is logged once per remote tip.** It needs a person, and its
violation says so every pass; the warning repeated it 25 times in two hours
(`lore-eden/integration/lor-shared-groundwork-52`, 2026-12-17).

**A branch whose work is on the remote's base is backed up.** Publishing squashes
the tree, so the base holds the work and no remote ref holds the commits.
`lore-eden/integration/lor-shared-groundwork-52` was reported as about to lose 78
commits for 18 days after lore-eden #80 put them on main. `landing_commit` answers
it, as it does for the refresh that resets such a branch. Asked of `origin`'s base
only: a local base nobody pushed is on this disk alone, like the branch.

**A repository with no `origin` is reported, not pushed.** Its branches can
reach no remote until a person adds one, so each push failed the same way every
pass (lg898-canvas and lg898-canvas-2, four branches). The violation says so,
and stays until a remote exists.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path

from loregarden.models.domain import InvariantReentry, Workspace
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.backup_push_record import clear_refusal, record_refusal, refusal_at
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.git.git_subprocess import run_git, run_git_to_deadline
from loregarden.services.git.remote_base import REMOTE, has_origin
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.services.push_checkout import (
    BACKUP_PUSH_CHECKOUT_DIR,
    PushCheckoutError,
    push_checkout,
)
from loregarden.services.push_refusal_reason import read_failed_push
from loregarden.services.work_landed import landing_commit
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: A push of a branch carrying a milestone's whole history can be large.
PUSH_TIMEOUT_SECONDS = 600
#: The repair's own pushes get longer than a landing's: nobody waits on them, and a
#: pre-push hook spends much of its time in the capacity line before its suites run.
BACKUP_PUSH_TIMEOUT_SECONDS = 1500
#: A push stopped before any check failed is asked again after this long.
UNFINISHED_RETRY = timedelta(hours=6)
#: Pushes are not started past this much time in one pass; see the module.
PASS_PUSH_BUDGET_SECONDS = 900
#: git's exit status for "fatal": here, the remote could not be reached or read,
#: which happens before any hook runs.
GIT_FATAL_EXIT = 128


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


def _no_origin_detail(slug: str) -> str:
    return (
        f" {slug}'s repository has no `{REMOTE}` remote, so nothing can back this branch up "
        f"until one is added; it is not pushed until then."
    )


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


def _on_the_remote_base(repo_root: Path, branch: str, tip: str, base: str) -> bool:
    """Whether ``origin``'s base already holds everything ``branch`` adds.

    False when git cannot tell: the branch stays reported, which is the safe side.
    """
    base_sha = rev(repo_root, f"refs/remotes/{REMOTE}/{base}")
    if not base_sha:
        return False
    try:
        return bool(landing_commit(repo_root, tip, base_sha))
    except RuntimeError as exc:
        logger.warning(
            "landing backup: cannot tell whether %s/%s holds %s; still reported: %s",
            REMOTE,
            base,
            branch,
            exc,
        )
        return False


def _workspace_violations(session: Session, workspace: Workspace) -> list[Violation]:
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return []
    violations: list[Violation] = []
    remote = has_origin(repo_root)
    base = base_branch(workspace) if remote else ""
    for branch, tip in sorted(integration_tips(repo_root).items()):
        if remote_refs_containing(repo_root, tip):
            continue
        if remote and _on_the_remote_base(repo_root, branch, tip, base):
            continue
        ahead = _ahead_count(repo_root, branch)
        diverged = diverged_remote_tip(repo_root, branch)
        detail = (
            f"{workspace.slug}: {branch} carries {ahead} landed commit(s) at {tip[:12]} that no "
            f"remote ref contains. A gc, a branch -D or a reclone loses every landed child of "
            f"this milestone."
        )
        if not remote:
            detail += _no_origin_detail(workspace.slug)
        if diverged is not None:
            detail += (
                f" {REMOTE}/{branch} is at {diverged[:12]}, which the local tip does not contain: "
                f"pushing would overwrite it, so this one needs a person."
            )
        refused = refusal_at(repo_root, branch, tip)
        if refused is not None:
            detail += (
                f" Its push at this tip at {refused.at} "
                + (
                    f"did not finish; it is asked again after {refused.retry_after}: "
                    if refused.retry_after
                    else "was refused, and is not retried until the branch moves: "
                )
                + refused.reason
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
    """Integration branches carrying landed work no remote holds. Read-only."""
    violations: list[Violation] = []
    for workspace in active_workspaces(session):
        try:
            violations.extend(_workspace_violations(session, workspace))
        except RuntimeError as exc:
            # read again next pass; one unreadable workspace must not hide the others
            logger.warning("landing backup: cannot read %s's branches: %s", workspace.slug, exc)
    return violations


def back_up_landings(
    session: Session,
    violations: Sequence[Violation],
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Push each unbacked integration branch, within the pass's budget.

    A diverged remote, a tip already refused and a repository with no `origin`
    are left alone; each is named in its violation.
    """
    if not violations:
        return 0
    roots = {
        workspace.slug: resolve_workspace_root(workspace)
        for workspace in active_workspaces(session)
    }
    started = clock()
    pushed = 0
    for index, violation in enumerate(violations):
        slug, _, branch = violation.subject_id.partition(":")
        repo_root = roots.get(slug)
        if repo_root is None:
            logger.warning("landing backup: %s is no longer an active workspace", slug)
            continue
        if not _pushable(repo_root, slug, branch):
            continue
        if clock() - started >= PASS_PUSH_BUDGET_SECONDS:
            logger.warning(
                "landing backup: %ss spent pushing this pass; %d branch(es) left for the next one",
                PASS_PUSH_BUDGET_SECONDS,
                len(violations) - index,
            )
            break
        if push_branch(repo_root, branch, BACKUP_PUSH_TIMEOUT_SECONDS):
            pushed += 1
    return pushed


#: (workspace, branch, remote tip) already warned about in this process.
_DIVERGED_LOGGED: set[tuple[str, str, str]] = set()


def _pushable(repo_root: Path, slug: str, branch: str) -> bool:
    """Whether a push of ``branch`` could do any good now; the violation says why not."""
    try:
        if not has_origin(repo_root):
            return False
        diverged = diverged_remote_tip(repo_root, branch)
        if diverged is not None:
            if (slug, branch, diverged) not in _DIVERGED_LOGGED:
                _DIVERGED_LOGGED.add((slug, branch, diverged))
                logger.warning(
                    "landing backup: %s/%s has diverged from %s; not force-pushing, a person "
                    "decides (named in its violation on every pass, logged once)",
                    slug,
                    branch,
                    REMOTE,
                )
            return False
    except RuntimeError as exc:
        logger.warning(
            "landing backup: cannot compare %s/%s with its remote: %s", slug, branch, exc
        )
        return False
    # silent-ok: a tip already refused is named, with its reason, in its violation every pass
    return not _refused_at_its_tip(repo_root, branch)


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


def push_branch(repo_root: Path, branch: str, timeout: float = PUSH_TIMEOUT_SECONDS) -> bool:
    """Fast-forward `origin/<branch>` to the local tip. False, loudly, on failure.

    Pushed from a clean checkout of the tip (`push_checkout`), never from the
    primary checkout: a pre-push hook tests the files on disk where `git push`
    runs. From blobert's primary checkout, ten commits behind and holding
    uncommitted work and a local `scratch/.env`, every refusal recorded on
    2026-12-17 tested that checkout and not the branch being pushed.

    A refusal is recorded against the tip it was made at (see the module), with
    the end of what the push printed, which is where a pre-push hook names the
    check that failed.
    """
    tip = _local_tip(repo_root, branch)
    if tip is None:
        return False
    try:
        with push_checkout(repo_root, tip, BACKUP_PUSH_CHECKOUT_DIR) as checkout:
            done = run_git_to_deadline(
                ["push", REMOTE, f"{tip}:refs/heads/{branch}"], cwd=checkout, timeout=timeout
            )
    except PushCheckoutError as exc:
        logger.warning(
            "landing backup: could not check out %s at %s to push from: %s", branch, tip[:12], exc
        )
        return False
    if done.returncode == 0:
        clear_refusal(repo_root, branch)
        logger.info("landing backup: %s is backed up on %s", branch, REMOTE)
        return True
    outcome = read_failed_push(done.returncode, done.output, timeout)
    logger.warning(
        "landing backup: could not push %s from %s: %s", branch, repo_root, outcome.reason
    )
    if done.returncode != GIT_FATAL_EXIT:
        record_refusal(
            repo_root,
            branch,
            tip,
            outcome.reason,
            retry_in=None if outcome.refused else UNFINISHED_RETRY,
        )
    return False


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
