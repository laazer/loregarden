"""The inbox card a published tree files when only a person can merge its PR.

A child ticket is done once it lands on its tree's integration branch, and the
tree's PR carries it to the base. Where the workspace leaves the merge step off
(`tree_auto_merge`), nothing queues that PR, and `tree_delivery` reads the tree
``published``: owned, by a person. Nobody told the person. On 2026-12-31 six
loremaker tickets read done with their work in two open PRs that no card named.

So such a tree has one card on its root, naming the finished tickets the base
lacks. Approving it queues the PR (`tree_merge_cards.queue_on_approve`).
Rejecting it means "not yet": it stays closed until more work lands on the tree.
Ignoring it does that for a few days (`card_answers`). It closes by itself once the PR is queued, the base holds the work,
or a publish failure takes over (its own card).

What decides it is the queue, not the setting. A publish queues its PR when it
runs, and never again for the same tip, so turning the merge step on leaves the
PRs already open where they were: blobert had four when it was turned on there.
A PR the queue stopped has its own card, until a person ignores that one and the
few days pass: then it waits like any other, and this card says why it stopped.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    HumanActionTier,
    InvariantReentry,
    MergeQueueEntry,
    MergeQueueState,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.base_delivery import base_shas, holder
from loregarden.services.card_answers import ASK_AGAIN_AFTER, answer_stands
from loregarden.services.git.git_automation_config import (
    base_branch,
    enabled_steps,
    resolve_git_automation,
)
from loregarden.services.git.git_merge_noco import is_ancestor
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.merge_queue_cards import queue_card_title
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.publish_cards import pending_publish_card
from loregarden.services.publish_tree import published_branch, tree_chain
from loregarden.services.root_cards import close_cards, file_card, pending_cards
from loregarden.services.target_branch import subtree_root
from loregarden.services.tree_merge_cards import MERGE_CARD_PREFIX, card_title
from loregarden.services.tree_publish_scheduler import publish_in_flight
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

RESOLVED_BY_SWEEP = "automation"
#: Finished tickets a card names before it only counts them.
_NAMED = 10
#: How much of the queue's reason the card repeats.
_REASON_CHARS = 300
_STOPPED = (MergeQueueState.FAILED, MergeQueueState.TIMED_OUT)


@dataclass(frozen=True)
class WaitingMerge:
    """A tree whose published work reaches the base only if a person queues its PR."""

    root: Ticket
    branch: str
    base: str
    #: The tip it published (`Ticket.landed_sha`), which its card answers for.
    sha: str
    #: The finished tickets on the branch the base lacks, by external id.
    finished: tuple[str, ...]
    #: Why the queue stopped it, when it did.
    stopped: str = ""


@dataclass(frozen=True)
class _Reading:
    """One pass over the published trees."""

    waiting: dict[str, WaitingMerge]
    #: Roots git could not answer for: their cards are neither filed nor closed.
    unknown: frozenset[str]


# -- finding them ---------------------------------------------------------------


def _read(session: Session) -> _Reading:
    waiting: dict[str, WaitingMerge] = {}
    unknown: set[str] = set()
    for workspace in active_workspaces(session):
        repo_root = resolve_workspace_root(workspace)
        if not (repo_root / ".git").exists():
            continue
        for root in _published_roots(session, workspace):
            try:
                found = _waiting(session, workspace, repo_root, root)
            except RuntimeError as exc:
                # asked again next pass; its card, if any, stays as it is
                logger.warning(
                    "Could not tell whether %s waits for a merge: %s", root.external_id, exc
                )
                unknown.add(root.id)
                continue
            if found is not None:
                waiting[root.id] = found
    return _Reading(waiting, frozenset(unknown))


def _published_roots(session: Session, workspace: Workspace) -> list[Ticket]:
    """Tree roots with a landing the base has not been recorded holding."""
    tickets = session.exec(
        select(Ticket)
        .where(Ticket.workspace_id == workspace.id)
        .where(Ticket.landed_sha != "", Ticket.on_base_sha == "")
        .where(Ticket.work_item_type != WorkItemType.INITIATIVE)
    ).all()
    return [ticket for ticket in tickets if subtree_root(session, ticket).id == ticket.id]


def _waiting(
    session: Session, workspace: Workspace, repo_root: Path, root: Ticket
) -> WaitingMerge | None:
    """``root``'s wait, or None when a person's merge is not what it needs.

    Raises `RuntimeError` when git cannot say whether the base holds the work.
    """
    steps = enabled_steps(tree_chain(resolve_git_automation(workspace, root)))
    if "open_pr" not in steps:
        return None
    branch, tip = published_branch(repo_root, root)
    if not tip or root.landed_branch != branch:
        return None
    if publish_in_flight(root.id) or pending_publish_card(session, root) is not None:
        return None
    entry = _newest_entry(session, root)
    if entry is not None and _queue_has_it(session, repo_root, root, entry):
        return None
    if _queue_merged_it(session, repo_root, root):
        return None
    base = base_branch(workspace)
    if holder(repo_root, root.landed_sha, base_shas(repo_root, base)):
        return None
    stopped = entry is not None and entry.state in _STOPPED and _carries(repo_root, entry, root)
    return WaitingMerge(
        root,
        branch,
        base,
        root.landed_sha,
        _finished(session, root, branch),
        entry.detail[:_REASON_CHARS] if entry is not None and stopped else "",
    )


def _newest_entry(session: Session, root: Ticket) -> MergeQueueEntry | None:
    return session.exec(
        select(MergeQueueEntry)
        .where(MergeQueueEntry.ticket_id == root.id)
        .order_by(col(MergeQueueEntry.enqueued_at).desc())
        .limit(1)
    ).first()


def _carries(repo_root: Path, entry: MergeQueueEntry, root: Ticket) -> bool:
    """Whether ``entry`` was cut from the tree's published tip or from a later one.

    The queue takes the branch's tip, which passes `Ticket.landed_sha` whenever the
    branch moved after its last recorded publish. Asked as equality, PR #1699 merged
    five tickets on 2027-01-01 and a card then asked a person to merge them.
    """
    return entry.head_sha == root.landed_sha or is_ancestor(
        repo_root, root.landed_sha, entry.head_sha
    )


def _queue_has_it(session: Session, repo_root: Path, root: Ticket, newest: MergeQueueEntry) -> bool:
    """Whether the tree's published tip is the merge queue's: live, or stopped (which
    files its own card). A withdrawn entry hands the merge back to a person."""
    if newest.state in (MergeQueueState.WITHDRAWN, MergeQueueState.MERGED):
        return False
    if newest.state not in _STOPPED:
        return True
    return _carries(repo_root, newest, root) and not _stop_card_lapsed(session, newest)


def _queue_merged_it(session: Session, repo_root: Path, root: Ticket) -> bool:
    """Whether any merged entry carried the published tip, whatever was queued since.

    Read from the queue because the base cannot always say: the merge may not be
    fetched yet, and a squash of a later tip may match nothing the older one holds.
    """
    merged = session.exec(
        select(MergeQueueEntry)
        .where(MergeQueueEntry.ticket_id == root.id)
        .where(MergeQueueEntry.state == MergeQueueState.MERGED)
        .order_by(col(MergeQueueEntry.enqueued_at).desc())
    ).all()
    return any(_carries(repo_root, entry, root) for entry in merged)


def _stop_card_lapsed(session: Session, entry: MergeQueueEntry) -> bool:
    """Whether a person ignored the stop's card, long enough ago to be asked again."""
    card = session.exec(
        select(Approval)
        .where(Approval.workspace_id == entry.workspace_id)
        .where(Approval.kind == ApprovalKind.HUMAN_ACTION)
        .where(Approval.title == queue_card_title(entry))
        .order_by(col(Approval.created_at).desc())
        .limit(1)
    ).first()
    return card is not None and card.status is ApprovalStatus.IGNORED and not answer_stands(card)


def _finished(session: Session, root: Ticket, branch: str) -> tuple[str, ...]:
    return tuple(
        session.exec(
            select(Ticket.external_id)
            .where(Ticket.workspace_id == root.workspace_id)
            .where(Ticket.landed_branch == branch, Ticket.on_base_sha == "")
            .where(Ticket.state == TicketState.DONE)
            .order_by(col(Ticket.ticket_number))
        ).all()
    )


# -- the card -------------------------------------------------------------------


def _message(tree: WaitingMerge) -> str:
    named = ", ".join(tree.finished[:_NAMED])
    if len(tree.finished) > _NAMED:
        named += f", and {len(tree.finished) - _NAMED} more"
    count = len(tree.finished)
    held = (
        f"{count} finished {'ticket is' if count == 1 else 'tickets are'} not on "
        f"`{tree.base}` yet: {named}."
        if count
        else f"Work that landed on `{tree.branch}` is not on `{tree.base}` yet."
    )
    stopped = f"The last time it was queued, it stopped: {tree.stopped}\n\n" if tree.stopped else ""
    return (
        f"{held}\n\n"
        f"The pull request for {tree.root.external_id} ({tree.root.title}) is open "
        f"but not in the merge queue, so it merges only when you queue it.\n\n"
        f"{stopped}"
        f"**Approve** puts it in the merge queue, which tests it on the latest `{tree.base}` "
        f"and merges it if that passes. **Reject** leaves it open; you are asked again "
        f"when more work lands on it. **Ignore** asks again in {ASK_AGAIN_AFTER.days} days."
    )


def _action(tree: WaitingMerge) -> PreparedAction:
    return PreparedAction(
        tier=HumanActionTier.MANUAL,
        attempted=f"Published {tree.branch} at {tree.sha} and opened its pull request.",
        command=(
            "./scripts/loregarden-cli.sh mcp call loregarden_enqueue_merge "
            f"ticket_id={tree.root.id}"
        ),
    )


def _answered(session: Session, tree: WaitingMerge) -> bool:
    """Whether a person's answer to a card for this very tip still stands."""
    answered = session.exec(
        select(Approval)
        .where(Approval.ticket_id == tree.root.id)
        .where(Approval.kind == ApprovalKind.HUMAN_ACTION)
        .where(Approval.title == card_title(tree.root))
        .where(Approval.status != ApprovalStatus.PENDING)
        .where(Approval.resolved_by != RESOLVED_BY_SWEEP)
        .where(col(Approval.tool_input_json).contains(tree.sha))
    ).all()
    return any(answer_stands(card) for card in answered)


def _owes_a_card(session: Session, tree: WaitingMerge) -> bool:
    pending = pending_cards(session, tree.root, card_title(tree.root))
    if pending:
        return pending[0].impact != _message(tree) or tree.sha not in pending[0].tool_input_json
    return not _answered(session, tree)


def _file_or_refresh(session: Session, tree: WaitingMerge) -> None:
    title, message, action = card_title(tree.root), _message(tree), _action(tree)
    pending = pending_cards(session, tree.root, title)
    if pending:
        card = pending[0]
        card.impact = message
        card.tool_input_json = action.model_dump_json()
        session.add(card)
        session.commit()
        return
    card = file_card(session, tree.root, title=title, level="medium", impact=message, action=action)
    logger.info("%s waits for a person to merge it; filed card %s", tree.branch, card.id)
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=tree.root.workspace_id,
        ticket_id=tree.root.id,
        payload={"approval_id": card.id, "branch": tree.branch, "base": tree.base},
    )


def _outlived(session: Session, reading: _Reading) -> list[Approval]:
    """Pending merge cards whose tree no longer waits for a person."""
    cards = session.exec(
        select(Approval)
        .where(Approval.kind == ApprovalKind.HUMAN_ACTION)
        .where(Approval.status == ApprovalStatus.PENDING)
        .where(col(Approval.title).startswith(MERGE_CARD_PREFIX))
    ).all()
    settled = reading.waiting.keys() | reading.unknown
    return [card for card in cards if card.ticket_id not in settled]


# -- the invariant --------------------------------------------------------------


def _violations(session: Session) -> list[Violation]:
    reading = _read(session)
    owed = [
        Violation(
            subject_id=tree.root.id,
            ticket_id=tree.root.id,
            entered_at=None,
            detail=f"{tree.branch}'s pull request waits for a person, and no current card says so",
        )
        for tree in reading.waiting.values()
        if _owes_a_card(session, tree)
    ]
    outlived = [
        Violation(
            subject_id=card.id,
            ticket_id=card.ticket_id,
            entered_at=None,
            detail=f"{card.title!r} is still open, but the tree no longer waits for a person",
        )
        for card in _outlived(session, reading)
    ]
    return owed + outlived


def _settle(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {violation.subject_id for violation in violations}
    # Re-read: the PR may have been queued, or its card answered, since detection.
    reading = _read(session)
    settled = 0
    for tree in reading.waiting.values():
        if tree.root.id in wanted and _owes_a_card(session, tree):
            _file_or_refresh(session, tree)
            settled += 1
    for card in _outlived(session, reading):
        root = session.get(Ticket, card.ticket_id) if card.ticket_id else None
        if card.id not in wanted or root is None:
            continue
        settled += len(
            close_cards(
                session,
                root,
                card.title,
                caller="tree_merge_sweep._settle",
                resolved_by=RESOLVED_BY_SWEEP,
                payload={"reason": "no longer waits for a person to merge it"},
            )
        )
    return settled


TREES_WAITING_FOR_A_MERGE_ARE_CARDED = Invariant(
    name="trees_waiting_for_a_merge_are_carded",
    ticket="lg-milestone-that-771",
    statement=(
        "every published tree whose PR is not in the merge queue has one inbox card naming the "
        "finished tickets its base lacks, unless a person answered it for that tip, and no "
        "such card outlives the wait"
    ),
    detect=_violations,
    repair=_settle,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 31),
    expected_because=(
        "a workspace may leave the merge step off, so each publish there ends waiting for a "
        "person, and a person may merge the PR on GitHub without touching the card; this pass "
        "is what files and closes it"
    ),
)
