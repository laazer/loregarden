"""Finished tickets leave no local branch whose work already landed (lg-ticket-branches-3075).

Releasing a finished ticket's worktree removes the checkout and keeps the
branch on purpose (`release_ticket_worktree`), and nothing removed the branch
afterwards. Only chat branches have a sweep (`chat_branch_sweep`). A cleanup on
2026-12-07 deleted about 420 local branches by hand; measured right after it,
67 branches of done or won't-do tickets with no active tree were still there
across four repositories, and 64 of them held nothing their base did not.

A branch goes here only when deleting it destroys nothing:

- every ticket whose worktree row records it is finished, and none has
  anything running on it (`ticket_is_driven`) or is a nightly canary's;
- no checkout uses it (`git worktree list`), whether or not a row owns that
  checkout, so `checkouts_keep_their_branch` cannot be made true by this;
- it is not the ticket's target or the workspace's base branch itself, whose
  content trivially "contains" it;
- every file it changed is byte-identical in the ticket's target or the
  workspace's base branch (`branch_holding_the_work`, the receipt's own proof).

Only the local ref. A remote copy is the remote's: GitHub deletes a PR's
branch when it merges, and `chat_branch_sweep` is the opt-in for the rest.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Ticket, Workspace, Worktree
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.branch_triage_service import delete_branch
from loregarden.services.canary_guard import canary_run_for
from loregarden.services.finished_ticket_trees import ticket_is_driven
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.invariants import Violation
from loregarden.services.target_branch import target_branch_name
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_receipt import branch_holding_the_work
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_HEADS = "refs/heads/"


@dataclass(frozen=True)
class LandedBranch:
    """A finished ticket's local branch whose work is already in `held_by`."""

    workspace: Workspace
    repo_root: Path
    ticket: Ticket
    #: The newest worktree row that records the branch: the finding's subject.
    worktree: Worktree
    branch: str
    held_by: str


def _git_lines(repo_root: Path, *args: str) -> list[str] | None:
    """Output lines of a read-only git command, or None when it failed."""
    result = run_git(
        ["-C", str(repo_root), *args], capture_output=True, text=True, timeout=30, check=False
    )
    if result.returncode != 0:
        logger.warning(
            "git %s failed in %s: %s", " ".join(args), repo_root, (result.stderr or "").strip()
        )
        return None
    return result.stdout.splitlines()


def _local_branches(repo_root: Path) -> set[str] | None:
    lines = _git_lines(repo_root, "for-each-ref", "--format=%(refname:short)", _HEADS)
    return None if lines is None else {line for line in lines if line}


def _checked_out_branches(repo_root: Path) -> set[str] | None:
    """Every branch some checkout of this repository has as its HEAD."""
    lines = _git_lines(repo_root, "worktree", "list", "--porcelain")
    if lines is None:
        return None
    prefix = f"branch {_HEADS}"
    return {line.removeprefix(prefix) for line in lines if line.startswith(prefix)}


def _rows_by_branch(session: Session, workspace: Workspace) -> dict[str, list[Worktree]]:
    rows = session.exec(
        select(Worktree)
        .where(
            Worktree.workspace_id == workspace.id,
            col(Worktree.chat_session_id).is_(None),
            col(Worktree.ticket_id).is_not(None),
            Worktree.branch != "",
        )
        .order_by(col(Worktree.created_at).desc())
    ).all()
    by_branch: dict[str, list[Worktree]] = defaultdict(list)
    for row in rows:
        by_branch[row.branch].append(row)
    return by_branch


def _finished_and_idle(session: Session, ticket: Ticket) -> bool:
    """Closed, not a canary's, and with nothing queued or running on it."""
    return (
        ticket.state in CLOSED_TICKET_STATES
        and canary_run_for(session, ticket) is None
        and not ticket_is_driven(session, ticket)
    )


def _landed_in_workspace(session: Session, workspace: Workspace) -> list[LandedBranch]:
    by_branch = _rows_by_branch(session, workspace)
    if not by_branch:
        return []
    repo_root = resolve_workspace_root(workspace)
    existing = _local_branches(repo_root)
    checked_out = _checked_out_branches(repo_root)
    if existing is None or checked_out is None:
        # Unreadable is not "none landed": the warning above names the repo,
        # and nothing is deleted from a repository this pass could not read.
        return []
    base = base_branch(workspace)
    found: list[LandedBranch] = []
    # Each surviving candidate costs two git processes per holder, every pass.
    # ceiling: 200 candidates — upgrade: reuse branch_landed.landed_branches' memo
    for branch, rows in by_branch.items():
        if branch not in existing or branch in checked_out:
            continue
        tickets = [session.get(Ticket, row.ticket_id) for row in rows]
        if not all(
            ticket is not None and _finished_and_idle(session, ticket) for ticket in tickets
        ):
            continue
        newest, ticket = rows[0], tickets[0]
        holders = tuple(
            name
            for name in (target_branch_name(session, ticket, workspace), base)
            if name != branch
        )
        held_by = branch_holding_the_work(repo_root, f"{_HEADS}{branch}", holders)
        if held_by:
            found.append(LandedBranch(workspace, repo_root, ticket, newest, branch, held_by))
    return found


def landed_finished_branches(session: Session) -> list[LandedBranch]:
    """Every finished ticket's local branch that deleting would lose nothing from."""
    found: list[LandedBranch] = []
    for workspace in active_workspaces(session):
        found.extend(_landed_in_workspace(session, workspace))
    return found


def finished_branches_already_landed(session: Session) -> list[Violation]:
    """Entered at the ticket's close: its branch could have gone once its tree did."""
    return [
        Violation(
            subject_id=landed.worktree.id,
            ticket_id=landed.ticket.id,
            entered_at=landed.ticket.resolved_at,
            detail=f"{landed.ticket.external_id} is {landed.ticket.state.value}, and everything "
            f"{landed.branch} changed is already in {landed.held_by} ({landed.workspace.slug})",
        )
        for landed in landed_finished_branches(session)
    ]


def delete_landed_finished_branches(session: Session, violations: Sequence[Violation]) -> int:
    """Delete exactly the branches this pass detected, reading every premise again.

    Through `branch_triage_service.delete_branch`, the one owner of local
    branch deletion: it refuses a branch with a checkout on it, the base, and
    an integration branch holding landings its base lacks
    (`landing_survival`). `force` because the content proof above is the
    check: a squash-merged branch's commits are reachable from nothing else,
    which is exactly what `force` waives. A refusal is left for the next pass,
    and said.
    """
    wanted = {v.subject_id for v in violations}
    deleted: list[str] = []
    for landed in landed_finished_branches(session):
        if landed.worktree.id not in wanted:
            continue
        try:
            outcome = delete_branch(session, landed.workspace, landed.branch, force=True)
            why = "" if outcome.deleted else outcome.detail or outcome.outcome.value
        except ValueError as refused:
            why = str(refused)
        if why:
            logger.warning(
                "Could not delete %s's landed branch %s in %s: %s",
                landed.ticket.external_id,
                landed.branch,
                landed.workspace.slug,
                why,
            )
            continue
        deleted.append(f"{landed.workspace.slug}:{landed.branch}")
    if deleted:
        logger.warning(
            "Deleted %d finished ticket branch(es) whose work is already on base: %s",
            len(deleted),
            ", ".join(deleted[:20]),
        )
    return len(deleted)
