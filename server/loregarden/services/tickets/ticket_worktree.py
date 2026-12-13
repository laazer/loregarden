"""Which checkout a ticket's run executes in.

Runs used to execute in the shared workspace checkout and switch its branch
with `checkout -B` on the way in. That is the mechanism behind two known
failure modes: a crash mid-run leaves the shared tree on a half-applied ticket
branch, and two tickets cannot run at once without overwriting each other's
files.

This module puts the ticket's own worktree in front of that: the first stage
cuts it (branch and all), every later stage reuses it, and the shared checkout
is never touched. Policy still decides — a workspace with `git.worktree` off
keeps the old in-place behaviour.

Separate from `workspace_paths` because that module is imported *by*
`worktree_service`; resolving a worktree here rather than there is what keeps
the import graph acyclic.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import AgentRun, PrimaryCheckoutUse, Ticket, Workspace
from loregarden.services.branch_takes_target import MergeTurnSeat
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.primary_checkout import require_clean_checkout
from loregarden.services.recorded_paths import ticket_recorded_paths
from loregarden.services.target_branch import IntegrationConflictError, resolve_target_branch
from loregarden.services.workspace_paths import resolve_run_root, resolve_workspace_root
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TicketCheckout:
    """The directory a ticket's run lives in, and the parent it was cut from.

    ``parent_branch`` empty means unset: callers omit the live-base path rather
    than treating the shared checkout as cut from main.
    """

    path: Path
    parent_branch: str = ""


def resolve_ticket_checkout(
    session: Session, ticket: Ticket, workspace: Workspace
) -> TicketCheckout:
    """The checkout a ticket's run lives in, plus the parent it was cut from.

    One active-worktree lookup. A missing directory is the workspace root with
    parent unset: merge-base must not run against the shared checkout.
    """
    workspace_root = resolve_workspace_root(workspace)
    service = WorktreeService(session, repo_path=str(workspace_root))
    worktree = service.active_worktree_for_ticket(ticket.id)
    if worktree and worktree.worktree_path and Path(worktree.worktree_path).is_dir():
        return TicketCheckout(Path(worktree.worktree_path), worktree.parent_branch)
    return TicketCheckout(workspace_root)


def resolve_ticket_root(session: Session, ticket: Ticket, workspace: Workspace) -> Path:
    """Where this ticket's branch and work live on disk right now.

    Read-only counterpart to :func:`resolve_execution_root`: operator actions
    (commit, push, open a PR) have to reach the tree the stages actually wrote
    to, but must not conjure a worktree for a ticket that never ran.
    """
    return resolve_ticket_checkout(session, ticket, workspace).path


def resolve_execution_root(
    session: Session,
    run: AgentRun,
    ticket: Ticket,
    workspace: Workspace,
    *,
    stale_target_ok: bool = False,
    resolve_target: Callable[[], str] | None = None,
) -> Path:
    """The directory this run should execute in, creating a worktree if needed.

    A run that already has a worktree (the parallel queue and stage fan-out
    both assign one before dispatch) keeps it. Otherwise the ticket's shared
    worktree is created on first use and reused by every later stage.

    Falls back to the shared checkout rather than failing the run — a worktree
    that cannot be cut is a degraded run, not a dead ticket — but only onto a
    checkout holding nothing but this ticket's own work. Anything else raises
    `DirtyPrimaryCheckoutError` for the caller to park on (864).

    ``stale_target_ok`` is for chat turns. A stage run refuses to start on an
    integration branch that cannot take its base, because the work it builds
    would not merge; a chat turn about the ticket does not build anything that
    lands, so it runs on the branch as it is. The conflict is already in the
    inbox by then (`resolve_target_branch` files the card before raising).
    Before this, one conflicting commit on `main` made the triage chat answer
    "unavailable" for every ticket in the tree.

    ``resolve_target`` is for the single-agent dispatch path, which resolves the
    same target a second line later to refresh the tree onto it. Resolving is a
    *write* against refs every worktree of the repository shares
    (`ensure_integration_branch`, `refresh_from_tips`, and behind them a
    blocking merge turn with an inbox card), so a caller that has already
    answered the question hands the answer over rather than paying for it twice
    (lg-milestone-that-918). It is not a second way of *deciding* the answer:
    omitted, this module resolves for itself exactly as it always has. Passing
    it together with ``stale_target_ok`` is refused — they encode two different
    policies for the same question, and honouring one silently would give a
    caller an answer it did not ask for.
    """
    if stale_target_ok and resolve_target is not None:
        raise ValueError(
            "resolve_execution_root takes stale_target_ok or resolve_target, not both: "
            "a told target carries its caller's conflict policy, and stale_target_ok "
            "is a different one for the same question"
        )
    workspace_root = resolve_workspace_root(workspace)
    if run.worktree_id:
        root = resolve_run_root(session, run, workspace_root)
        if root == workspace_root:
            # The run's worktree is gone and this is the same fallback.
            _require_clean_fallback(session, ticket, workspace_root)
        return root

    config = resolve_git_automation(workspace, ticket)
    if not config.worktree:
        _require_clean_fallback(session, ticket, workspace_root)
        return workspace_root

    # Cut from the branch this ticket's work will land on, not from the base:
    # a sibling's landed work lives on the integration branch and never on
    # main until the tree completes (lg-milestone-that-769).
    try:
        target = (
            resolve_target()
            if resolve_target is not None
            else resolve_target_branch(
                session,
                ticket,
                workspace,
                repo_root=workspace_root,
                merge_conflicts=not stale_target_ok,
            )
        )
    except IntegrationConflictError as exc:
        if not stale_target_ok:
            raise
        logger.warning(
            "Chat turn for %s runs on %s without %s: %s",
            ticket.external_id,
            exc.branch,
            exc.base,
            exc,
        )
        target = exc.branch
    service = WorktreeService(session, repo_path=str(workspace_root))
    worktree = service.get_or_create_for_ticket(
        ticket,
        run.id,
        parent_branch=target,
        # A chat turn that tolerates a stale target does not wait on a merge turn.
        seat=None if stale_target_ok else MergeTurnSeat(session, workspace, ticket),
    )
    if not worktree:
        logger.warning(
            "Could not create a worktree for ticket %s; running in the shared checkout %s",
            ticket.id,
            workspace_root,
        )
        _require_clean_fallback(session, ticket, workspace_root)
        return workspace_root

    run.worktree_id = worktree.id
    session.add(run)
    session.commit()
    return Path(worktree.worktree_path)


def _require_clean_fallback(session: Session, ticket: Ticket, workspace_root: Path) -> None:
    """The shared checkout may hold this ticket's own uncommitted work, and nothing else.

    With worktrees off, a ticket's earlier stage leaves its files there; those
    are the ticket's, not an operator's, and refusing on them would park every
    later stage on its own predecessor (decided with the operator, 864).
    """
    require_clean_checkout(
        workspace_root,
        use=PrimaryCheckoutUse.TICKET_FALLBACK,
        ignoring=ticket_recorded_paths(session, ticket),
    )
