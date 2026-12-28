"""A passing canary leaves no ticket behind: its checkout, its branches and its rows go.

Three steps, in an order that never strands anything:

1. **The checkouts.** Each canary ticket's active worktree goes through
   `retire_worktree`, the one removal gate, with the canary's premise set
   (`worktree_lifecycle.canary_keep_reason`): a live claimant still holds it,
   but not the receipt, since a canary's work never lands by design
   (`canary_guard`) and that gate would keep every one of them.
2. **The branches.** The tickets' own branches and the root's integration
   branch, through `branch_triage_service.delete_branch` with ``force`` (the
   commits are throwaway, and that function records an integration branch's
   removal in the branch-move ledger).
3. **The rows.** Every row that names the tickets, found by walking the schema's
   own foreign keys (`tickets.ticket_rows.purge_ticket_rows`, which
   `TicketService.delete_ticket` uses too). A pending card on them (a block
   decision, a rework pause, a gate) is closed first, as ignored with the
   reason and announced, so the inbox drops it rather than losing it silently.

A step that fails stops the purge before the rows go: deleting the ticket while
its checkout is still on disk would orphan the checkout with no row naming it.
The failure is returned (`PurgeOutcome`), recorded on the canary row, and the
next reconciliation pass tries again.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    Ticket,
    Workspace,
    WorkspaceCanaryRun,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.branch_triage_service import delete_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.stale_stage_cards import announce_closed, close_card
from loregarden.services.target_branch import integration_branch_for
from loregarden.services.tickets.ticket_rows import purge_ticket_rows
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_lifecycle import canary_keep_reason, retire_worktree
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session, col, select


@dataclass(frozen=True)
class PurgeOutcome:
    ok: bool
    #: Why it did not finish; empty when it did.
    detail: str = ""


def unpurged_note(run: WorkspaceCanaryRun) -> str:
    """Why a finished canary's tickets are still there, or "" when they are gone or going."""
    if not run.purge_error:
        return ""
    return (
        f" Its tickets are not removed yet: {run.purge_error}. The reconciliation pass "
        "retries the removal."
    )


def canary_tickets(session: Session, run: WorkspaceCanaryRun) -> list[Ticket]:
    """The canary's tickets: its root and everything under it, or the feature alone."""
    seeds = [tid for tid in (run.canary_root_ticket_id, run.canary_ticket_id) if tid]
    found: dict[str, Ticket] = {}
    frontier = [t for t in (session.get(Ticket, tid) for tid in seeds) if t is not None]
    while frontier:
        for ticket in frontier:
            found[ticket.id] = ticket
        frontier = [
            child
            for child in session.exec(
                select(Ticket).where(
                    col(Ticket.parent_ticket_id).in_([t.id for t in frontier]),
                )
            ).all()
            if child.id not in found
        ]
    return list(found.values())


def _live_runs(session: Session, ticket_ids: list[str]) -> int:
    return len(
        session.exec(
            select(AgentRun.id).where(
                col(AgentRun.ticket_id).in_(ticket_ids),
                col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES),
            )
        ).all()
    )


def _remove_checkouts(session: Session, repo_root: str, tickets: list[Ticket]) -> list[str]:
    service = WorktreeService(session, repo_path=repo_root)
    errors: list[str] = []
    for ticket in tickets:
        worktree = service.active_worktree_for_ticket(ticket.id)
        if worktree is None:
            continue
        retired = retire_worktree(session, service, worktree, keep_reason=canary_keep_reason)
        if retired.refusal is not None:
            errors.append(
                f"checkout {worktree.worktree_path} was not removed: "
                f"{retired.refusal.value} ({retired.detail})"
            )
    # A released checkout is still in `git worktree list` until pruned, and
    # `delete_branch` refuses a branch any listed worktree has checked out.
    pruned = run_git(["worktree", "prune"], cwd=repo_root, capture_output=True, text=True)
    if pruned.returncode != 0:
        errors.append(f"git worktree prune failed: {(pruned.stderr or '').strip()}")
    return errors


def _branches(root: Ticket | None, tickets: list[Ticket]) -> list[str]:
    names = [resolve_ticket_branch(ticket) for ticket in tickets]
    if root is not None:
        names.append(integration_branch_for(root))
    return list(dict.fromkeys(name for name in names if name))


def _remove_branches(
    session: Session, workspace: Workspace, root: Ticket | None, tickets: list[Ticket]
) -> list[str]:
    errors: list[str] = []
    for branch in _branches(root, tickets):
        try:
            deletion = delete_branch(session, workspace, branch, force=True)
        except ValueError as exc:
            errors.append(f"branch {branch} was not deleted: {exc}")
            continue
        if deletion.reason:
            errors.append(f"branch {branch} was not deleted: {deletion.reason} {deletion.detail}")
    return errors


def _close_pending_cards(session: Session, run: WorkspaceCanaryRun, ticket_ids: list[str]) -> None:
    pending = session.exec(
        select(Approval).where(
            col(Approval.ticket_id).in_(ticket_ids), Approval.status == ApprovalStatus.PENDING
        )
    ).all()
    why = (
        f"The {run.night} nightly canary's tickets were removed; nothing waits on this card. "
        "What the canary found is on its row and in the doctor."
    )
    for card in pending:
        close_card(session, card, why)
    if pending:
        session.commit()
        for card in pending:
            announce_closed(session, card)


def purge_canary(session: Session, run: WorkspaceCanaryRun) -> PurgeOutcome:
    """Remove a finished canary's checkouts, branches, pending cards and ticket rows."""
    workspace = session.get(Workspace, run.workspace_id)
    if workspace is None:
        return PurgeOutcome(False, f"workspace {run.workspace_id} no longer exists")
    tickets = canary_tickets(session, run)
    if not tickets:
        return PurgeOutcome(True)
    ids = [ticket.id for ticket in tickets]
    live = _live_runs(session, ids)
    if live:
        return PurgeOutcome(False, f"{live} run(s) on the canary are still live")
    root = session.get(Ticket, run.canary_root_ticket_id) if run.canary_root_ticket_id else None
    repo_root = resolve_workspace_root(workspace)
    errors = _remove_checkouts(session, str(repo_root), tickets)
    if not errors:
        errors = _remove_branches(session, workspace, root, tickets)
    if errors:
        return PurgeOutcome(False, "; ".join(errors))
    _close_pending_cards(session, run, ids)
    purge_ticket_rows(session, ids)
    return PurgeOutcome(True)
