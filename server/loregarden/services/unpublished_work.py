"""Finished work in a workspace that never publishes, and the card that asks about it.

A workspace whose git settings stop before the pull request (`default.yaml`'s
do, so every workspace nobody wrote a profile for) publishes nothing: its
tickets finish on local branches, `unpublished_trees` skips it by design, and
`tree_merge_sweep` only reads trees with a PR. blobert, lore-eden and tinkercg
each ran that way until someone went looking for their work.

It is one setting, so it is one card per workspace, however many trees wait.
Approving it turns publishing on, up to an open PR, and publishes what waits.
`unpublished_work_sweep` files and closes the card.

Apart from that sweep so `ApprovalService` can act on a card without importing
the invariants, which import their way back to it.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services.base_delivery import base_shas, holder
from loregarden.services.git.git_automation_config import (
    base_branch,
    enabled_steps,
    profile_git,
    resolve_git_automation,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.orchestration_profile import PRESERVED_GIT_KEYS, update_git_config
from loregarden.services.publish_tree import published_branch, tree_chain
from loregarden.services.tree_publish_scheduler import schedule_tree_publish
from loregarden.services.tree_root import subtree_root
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

#: Every card's title starts with this; the sweep finds them by it.
UNPUBLISHED_CARD_PREFIX = "Finished work is not published: "


@dataclass(frozen=True)
class UnpublishedWork:
    """One root's finished work, on a branch its workspace will never publish."""

    root: Ticket
    branch: str
    #: The finished tickets on the branch the base lacks, by external id.
    finished: tuple[str, ...]


def card_title(workspace: Workspace) -> str:
    return f"{UNPUBLISHED_CARD_PREFIX}{workspace.slug}"


def is_unpublished_card(approval: Approval) -> bool:
    return approval.kind is ApprovalKind.HUMAN_ACTION and approval.title.startswith(
        UNPUBLISHED_CARD_PREFIX
    )


def unpublished_work(session: Session, workspace: Workspace) -> list[UnpublishedWork]:
    """Every root holding finished work this workspace will not publish, oldest first.

    Empty when the workspace opens PRs. A ticket that opted out of publishing in
    a workspace that does publish is a person's choice about that ticket, and is
    not reported. Raises `RuntimeError` when git or the profile cannot be read.
    """
    if _opens_prs(workspace):
        return []
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return []
    roots = _finished_by_root(session, workspace)
    if not roots:
        return []
    bases = base_shas(repo_root, base_branch(workspace))
    if not bases:
        return []
    found: list[UnpublishedWork] = []
    for root, tickets in roots:
        if _opens_prs(workspace, root):
            continue
        branch, tip = published_branch(repo_root, root)
        finished = tuple(
            t.external_id for t in tickets if t.landed_branch == branch or t.id == root.id
        )
        if tip and finished and not holder(repo_root, tip, bases):
            found.append(UnpublishedWork(root, branch, finished))
    return found


def _opens_prs(workspace: Workspace, root: Ticket | None = None) -> bool:
    return "open_pr" in enabled_steps(tree_chain(resolve_git_automation(workspace, root)))


def _finished_by_root(session: Session, workspace: Workspace) -> list[tuple[Ticket, list[Ticket]]]:
    """Done tickets the base is not recorded holding, under the root each lands with."""
    tickets = session.exec(
        select(Ticket)
        .where(Ticket.workspace_id == workspace.id)
        .where(Ticket.state == TicketState.DONE)
        .where(Ticket.on_base_sha == "", Ticket.no_diff_reason == "")
        .where(Ticket.work_item_type != WorkItemType.INITIATIVE)
        .order_by(col(Ticket.ticket_number))
    ).all()
    grouped: dict[str, tuple[Ticket, list[Ticket]]] = {}
    for ticket in tickets:
        root = subtree_root(session, ticket)
        grouped.setdefault(root.id, (root, []))[1].append(ticket)
    return list(grouped.values())


def publish_on_approve(session: Session, approval: Approval) -> None:
    """Approving the card turns publishing on and publishes what waits.

    Raises `ValueError`, with the card still pending and nothing changed, when
    there is no remote to publish to or the settings cannot be read or written.
    """
    if not is_unpublished_card(approval):
        return
    workspace = session.get(Workspace, approval.workspace_id)
    if workspace is None:
        raise ValueError("This card's workspace is gone, so there is nothing to publish.")
    remote = run_git(["remote", "get-url", "origin"], cwd=resolve_workspace_root(workspace))
    if remote.returncode != 0:
        raise ValueError(
            f"{workspace.slug} has no `origin` remote to publish to. Add one, then approve again."
        )
    try:
        waiting = unpublished_work(session, workspace)
        update_git_config(
            workspace,
            profile_git(workspace).model_copy(
                update={"commit": True, "push": True, "tree_open_pr": True}
            ),
            preserve=PRESERVED_GIT_KEYS - {"tree_open_pr"},
        )
    except (RuntimeError, OSError) as exc:
        raise ValueError(f"Publishing was not turned on for {workspace.slug}: {exc}") from exc
    for work in waiting:
        schedule_tree_publish(work.root.id, workspace.id)
