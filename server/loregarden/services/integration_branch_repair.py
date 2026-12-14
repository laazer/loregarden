"""Repair a tree's integration branch on request: what triage calls on a conflict card.

A tree whose integration branch cannot take its base has a "Merge conflict:"
card in the inbox, and until it clears no stage in the tree starts. The repair
for it already existed, split across the dispatch path (`target_branch`:
refresh, or move the branch to the base when the base already holds its work)
and the health sweep (`integration_branch_health`: hand a real conflict to the
merge turn). Neither could be asked for. Triage could read the card and
explain it, then had only the card's own advice to give: merge by hand, in a
throwaway worktree. For lg-external-harness-463 that meant 59 files of
conflicts in work main already held as one squash.

`repair_integration_branch` runs that same path now, for any ticket in the
tree. Every move goes through `integration_branch_moves.mover`, a
compare-and-swap with the landing guard and a ledger row. A branch holding
work the base lacks is never reset. A real conflict is handed to the merge
turn under its usual switch and budget. Whatever the outcome, the card is
brought in line with it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from loregarden.models.domain import Ticket, Workspace
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_boundary import current_branch
from loregarden.services.git.git_merge_noco import read_branch_tips
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.integration_branch_health import MergeTurn, schedule_merge_turn
from loregarden.services.integration_branch_moves import mover
from loregarden.services.integration_conflict_card import (
    clear_integration_conflict,
    report_integration_conflict,
)
from loregarden.services.integration_merge_budget import merge_turn_refusal
from loregarden.services.target_branch import (
    IntegrationConflictError,
    Refresh,
    integration_branch_for,
    refresh_from_tips,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_root import subtree_root
from loregarden.services.work_landed import landing_commit
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)


class RepairOutcome(StrEnum):
    #: The branch already held its base. Nothing moved.
    CURRENT = "current"
    #: The base merged in cleanly.
    MERGED = "merged"
    #: The base already held all of the branch's work (a squash), so the branch
    #: was moved to the base tip.
    RESET = "reset"
    #: A real conflict, handed to the merge turn. It runs in the background,
    #: and the card closes or says why it stays open when the turn ends.
    MERGE_TURN_STARTED = "merge_turn_started"
    #: A real conflict that no merge turn may take (the switch, budget or
    #: backoff in `detail`). It needs a person, and the card says so.
    CONFLICTED = "conflicted"
    #: The tree has no integration branch, so there is nothing to repair.
    NO_BRANCH = "no_branch"


@dataclass(frozen=True)
class IntegrationRepair:
    outcome: RepairOutcome
    root: str
    branch: str
    base: str
    #: The base commit holding the branch's work, on a reset.
    holder: str = ""
    files: tuple[str, ...] = field(default_factory=tuple)
    detail: str = ""


_REFRESHED = {
    Refresh.CURRENT: RepairOutcome.CURRENT,
    Refresh.MERGED: RepairOutcome.MERGED,
    Refresh.RESET: RepairOutcome.RESET,
}


def repair_integration_branch(session: Session, ticket: Ticket) -> IntegrationRepair:
    """Bring ``ticket``'s tree's integration branch up to its base, or say why not.

    Raises `ValueError` when the ticket has no workspace or no repository, and
    `TargetBranchError` when git cannot merge at all. Neither is an outcome
    the card should record.
    """
    root = subtree_root(session, ticket)
    workspace = workspace_for_ticket(session, root)
    if workspace is None:
        raise ValueError(f"Ticket {root.external_id} has no workspace, so no integration branch")
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        raise ValueError(f"{repo_root} is not a git repository")
    base = base_branch(workspace)
    branch = integration_branch_for(root)
    take_base_from_origin(repo_root, base)
    tips = read_branch_tips(repo_root, branch, base)
    if tips.error:
        raise ValueError(f"Cannot read {branch} and {base} in {repo_root}: {tips.error}")
    branch_sha, base_sha = tips.of(branch), tips.of(base)
    if not branch_sha:
        return IntegrationRepair(
            RepairOutcome.NO_BRANCH,
            root.external_id,
            branch,
            base,
            detail=f"{branch} does not exist; the tree's next ticket creates it from {base}",
        )
    move = mover(
        session,
        workspace,
        writer="integration_branch_repair.repair",
        why=f"repair {branch} so it takes {base} (asked for by triage)",
        repo_root=repo_root,
    )
    try:
        refreshed = refresh_from_tips(repo_root, tips, branch, base, move=move)
    except IntegrationConflictError as exc:
        return _conflicted(session, root, workspace, repo_root, exc, branch_sha)
    clear_integration_conflict(session, root, branch=branch, base=base)
    outcome = _REFRESHED[refreshed]
    holder = (
        landing_commit(repo_root, branch_sha, base_sha) if outcome is RepairOutcome.RESET else ""
    )
    return IntegrationRepair(outcome, root.external_id, branch, base, holder=holder)


def take_base_from_origin(repo_root: Path, base: str) -> str:
    """Fast-forward the local ``base`` ref to origin's, and say why it could not ("" when it did).

    The refresh merges the *local* base branch, while the publish cuts from the
    remote's (`publish_tree.publish_base`). A checkout whose base ref sits
    behind the remote therefore answers `current` — the branch already holds
    everything local `master` has — while the publish that follows conflicts
    with the base its PR targets, and the repair a person asked for is a dead
    end they can run forever. lmkr-execution-leaves-10 sat there: local
    `master` at 0581b030 against origin's 5ed182a2, which held the tree's own
    work as one squash.

    A fetch without ``+`` refuses anything but a fast-forward, so a base ref
    with local commits the remote lacks is left alone. The reason is logged and
    the repair goes on with the ref as it stands: a stale base is worth saying,
    not worth refusing the repair over.

    git also refuses to fetch into a branch that is checked out, and the
    primary checkout sits on its base branch as its resting state — so that
    refusal was not an edge, it was every repair run there. lg-carry-product-826
    blocked three times on a land-verify against a base the fix had already
    reached, while this function reported only a warning. A base checked out in
    ``repo_root`` is fast-forwarded in the working tree instead; a tree too
    dirty to take it keeps git's own refusal as the reason.
    """
    fetched = run_git(
        ["fetch", "--quiet", "origin", f"refs/heads/{base}:refs/heads/{base}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if fetched.returncode == 0:
        return ""
    reason = (fetched.stderr or fetched.stdout or "git fetch failed").strip()
    if current_branch(repo_root) == base:
        checked_out = _fast_forward_checked_out_base(repo_root, base)
        if not checked_out:
            return ""
        reason = checked_out
    logger.warning(
        "Repairing against the local %s in %s: it could not take origin's: %s",
        base,
        repo_root,
        reason,
    )
    return reason


def _fast_forward_checked_out_base(repo_root: Path, base: str) -> str:
    """Fast-forward the working tree sitting on ``base`` to origin's, or say why not.

    ``--ff-only`` keeps this as safe as the refspec fetch it stands in for: a
    base holding local commits the remote lacks is refused rather than
    rewritten, and so is a tree whose uncommitted work the base would
    overwrite.
    """
    fetched = run_git(
        ["fetch", "--quiet", "origin", base],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if fetched.returncode != 0:
        return (fetched.stderr or fetched.stdout or "git fetch failed").strip()
    merged = run_git(
        ["merge", "--ff-only", "--quiet", "FETCH_HEAD"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if merged.returncode == 0:
        return ""
    return (merged.stderr or merged.stdout or "git merge --ff-only failed").strip()


def _conflicted(
    session: Session,
    root: Ticket,
    workspace: Workspace,
    repo_root: Path,
    exc: IntegrationConflictError,
    branch_sha: str,
) -> IntegrationRepair:
    refusal = merge_turn_refusal(session, workspace, root, branch_sha=branch_sha)
    if refusal:
        report_integration_conflict(
            session, root, branch=exc.branch, base=exc.base, files=exc.files, automatic=refusal
        )
        return IntegrationRepair(
            RepairOutcome.CONFLICTED,
            root.external_id,
            exc.branch,
            exc.base,
            files=exc.files,
            detail=refusal,
        )
    schedule_merge_turn(
        MergeTurn(workspace.id, root.id, repo_root, exc.branch, exc.base, exc.files)
    )
    return IntegrationRepair(
        RepairOutcome.MERGE_TURN_STARTED,
        root.external_id,
        exc.branch,
        exc.base,
        files=exc.files,
        detail="the merge turn runs in the background; the card closes when it merges",
    )
