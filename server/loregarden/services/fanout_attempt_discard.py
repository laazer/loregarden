"""Remove one fan-out attempt's checkout and branch, through the receipt gate.

Shared by settling a group (`stage_fanout_service._discard_attempts`) and by
the invariant that retries a removal the gate refused at settle time
(`fanout_attempt_invariant.SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE`), so the two
cannot disagree about when a branch may go.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import StageFanoutAttempt, Worktree
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.worktree_lifecycle import fanout_attempt_keep_reason, retire_worktree
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session

logger = logging.getLogger(__name__)


def discard_attempt_tree(
    session: Session, service: WorktreeService, repo_root: str, attempt: StageFanoutAttempt
) -> bool:
    """Remove the attempt's checkout, then its branch. False when the gate kept them.

    Through the one receipt gate (lg-external-harness-1026 AC14). This used to
    call the removal seam directly and then `git branch -D` the attempt's
    branch: a losing attempt that went somewhere the keeper never did had its
    checkout removed and its only remaining ref deleted. The gate's premise
    for an attempt is `fanout_attempt_keep_reason`: nothing beyond its parent,
    or a promoted keeper that already contains its tip.
    """
    worktree = session.get(Worktree, attempt.worktree_id) if attempt.worktree_id else None
    if worktree:
        outcome = retire_worktree(
            session, service, worktree, keep_reason=fanout_attempt_keep_reason
        )
        if outcome.refusal is not None:
            # A premise that kept the tree and a removal that failed leave the
            # checkout equally owned; deleting the branch would take away the
            # only ref keeping the commits the refusal just protected.
            logger.warning(
                "Fan-out attempt %s: worktree %s at %s was not removed (%s); "
                "keeping branch %s instead of force-deleting its only ref",
                attempt.id,
                worktree.id,
                worktree.worktree_path,
                outcome.detail,
                attempt.branch,
            )
            return False
    if attempt.branch:
        deleted = run_git(  # py-org: allow-ref-write - a fan-out attempt branch, not an integration branch; reached only after the receipt gate released its tree
            ["branch", "-D", attempt.branch], cwd=repo_root, check=False, capture_output=True
        )
        if deleted.returncode != 0:
            logger.warning(
                "Could not delete discarded fan-out branch %s in %s; it is left behind",
                attempt.branch,
                repo_root,
            )
    return True
