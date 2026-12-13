"""Hold a tree's work while its integration branch cannot take its base and no merge turn may run.

Every stage run in a tree starts by bringing the tree's integration branch up to
its base (`target_branch.resolve_target_branch`). When that merge conflicts, the
agent's merge turn gets `max_conflict_resolve_attempts` tries per branch tip
(`integration_merge_budget`); once they are spent, every further run in the tree
fails at its checkout the same way, in under a second.

Nothing asked that before starting one. On 2026-12-02 lor-shared-groundwork-189
and -190 were started 22 times in 74 minutes after both attempts on
`integration/lor-shared-groundwork-52`'s tip 1ecfe56e734b were refused: the
lane's repair hold re-ran each block three times, the autopilot retried it, and
then started the sibling, which failed the same way. Each run refreshed the same
inbox card.

So this answers, before a dispatch, whether the run would refuse at that
checkout: the branch and its base are read (one `for-each-ref`), the merge is
previewed (a `merge-tree`, cached by the pair of tips in
`integration_branch_health`), and only a conflict that no merge turn may take
now is a hold. A turn that may still run is not a hold: the dispatch is how it
runs. The answer is keyed by the two tips, so the hold lifts by itself when
either moves: a new tip on the branch starts a fresh attempt budget, and a base
that no longer conflicts needs no turn at all. A base that moves and still
conflicts keeps the hold, because the budget is per branch tip and would refuse
the turn anyway.

The card in `integration_conflict_card` is the one surface; `surface` files or
refreshes it, keyed by branch, so a held tree has exactly one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from loregarden.models.domain import Ticket
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import read_branch_tips
from loregarden.services.integration_branch_health import preview_refresh
from loregarden.services.integration_conflict_card import report_integration_conflict
from loregarden.services.integration_merge_budget import merge_turn_refusal
from loregarden.services.target_branch import integration_branch_for
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_root import TargetBranchError, subtree_root
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TreeConflictHold:
    """A tree whose integration branch cannot take its base, with no merge turn left to try."""

    root: Ticket
    branch: str
    base: str
    branch_sha: str
    base_sha: str
    files: tuple[str, ...]
    #: Why no merge turn may run on ``branch_sha`` (`merge_turn_refusal`).
    refusal: str

    def sentence(self) -> str:
        """One line naming the branch, the files, why it is held, and what clears it.

        Stable for as long as the hold is the same, so a caller recording it
        once per change records it once.
        """
        files = ", ".join(self.files) or "files git did not name"
        return (
            f"waiting: `{self.branch}` cannot take `{self.base}` (conflicts in {files}) and no "
            f"automatic merge may run on it ({self.refusal}); run "
            f"`loregarden_repair_integration_branch` on a ticket in "
            f"{self.root.external_id or self.root.id[:8]}, or merge `{self.base}` into "
            f"`{self.branch}` by hand. Work in the tree starts again once either branch moves."
        )


def tree_conflict_hold(session: Session, ticket: Ticket) -> TreeConflictHold | None:
    """The hold on ``ticket``'s tree, or None when a run in it could get past its checkout.

    None too when the tree has no integration branch yet (the first cut creates
    it from the base, so there is nothing to conflict), and when git cannot
    answer: that is logged, and the dispatch's own refresh reports it in full.
    """
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return None
    root = subtree_root(session, ticket)
    try:
        branch = integration_branch_for(root)
    except TargetBranchError:
        # An initiative roots no landing tree; its milestones each hold their own.
        return None
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        # No repository to cut from: the dispatch's own checkout reports that.
        return None
    base = base_branch(workspace)
    tips = read_branch_tips(repo_root, branch, base)
    branch_sha, base_sha = tips.of(branch), tips.of(base)
    if tips.error:
        logger.warning(
            "Cannot read %s and %s in %s to check for a held conflict: %s",
            branch,
            base,
            repo_root,
            tips.error,
        )
        return None
    if not branch_sha or not base_sha:
        return None
    outcome = preview_refresh(repo_root, branch_sha, base_sha)
    if not outcome.conflicted:
        if not outcome.ok:
            logger.warning(
                "Could not preview %s taking %s in %s: %s",
                branch,
                base,
                repo_root,
                outcome.detail,
            )
        return None
    refusal = merge_turn_refusal(session, workspace, root, branch_sha=branch_sha)
    if not refusal:
        return None
    return TreeConflictHold(
        root=root,
        branch=branch,
        base=base,
        branch_sha=branch_sha,
        base_sha=base_sha,
        files=outcome.conflicted_files,
        refusal=refusal,
    )


def surface(session: Session, hold: TreeConflictHold) -> None:
    """File the tree's conflict card, or refresh the one already pending: one per branch."""
    report_integration_conflict(
        session,
        hold.root,
        branch=hold.branch,
        base=hold.base,
        files=hold.files,
        automatic=hold.refusal,
    )
