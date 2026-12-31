"""Files and closes the card for finished work its workspace never publishes.

What the card is about, and what approving it does, is `unpublished_work`'s.
One card per workspace, on the first root that waits. Rejecting it means "this
work stays local": it is not asked about again, and a card returns only when a
branch it did not name has finished work. Ignoring it does that for a few days
(`card_answers`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    HumanActionTier,
    InvariantReentry,
    Ticket,
    Workspace,
)
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.card_answers import ASK_AGAIN_AFTER, answer_stands
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.root_cards import close_cards, file_card
from loregarden.services.unpublished_work import (
    UNPUBLISHED_CARD_PREFIX,
    UnpublishedWork,
    card_title,
    unpublished_work,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

RESOLVED_BY_SWEEP = "automation"
#: Finished tickets a card names before it only counts them.
_NAMED = 10
_BRANCHES = "Finished work on: "


@dataclass(frozen=True)
class _Waiting:
    """One workspace's unpublished work, and the pending card about it."""

    workspace: Workspace
    work: list[UnpublishedWork]
    card: Approval | None


def _cards(session: Session, workspace: Workspace) -> list[Approval]:
    return list(
        session.exec(
            select(Approval)
            .where(Approval.workspace_id == workspace.id)
            .where(Approval.kind == ApprovalKind.HUMAN_ACTION)
            .where(Approval.title == card_title(workspace))
        ).all()
    )


def _read(session: Session) -> tuple[list[_Waiting], set[str]]:
    """Every workspace with unpublished work, and the ids of those nobody could read."""
    waiting: list[_Waiting] = []
    unknown: set[str] = set()
    for workspace in active_workspaces(session):
        try:
            work = unpublished_work(session, workspace)
        except RuntimeError as exc:
            # asked again next pass; its card, if any, stays as it is
            logger.warning("Could not read %s's unpublished work: %s", workspace.slug, exc)
            unknown.add(workspace.id)
            continue
        if work:
            pending = [
                card for card in _cards(session, workspace) if card.status is ApprovalStatus.PENDING
            ]
            waiting.append(_Waiting(workspace, work, pending[0] if pending else None))
    return waiting, unknown


def _message(item: _Waiting) -> str:
    finished = [external_id for work in item.work for external_id in work.finished]
    named = ", ".join(finished[:_NAMED])
    if len(finished) > _NAMED:
        named += f", and {len(finished) - _NAMED} more"
    base = base_branch(item.workspace)
    return (
        f"{len(finished)} finished {'ticket is' if len(finished) == 1 else 'tickets are'} only "
        f"on this machine, not on `{base}`: {named}.\n\n"
        f"{item.workspace.name} is not set up to push its work or open pull requests, so nothing "
        f"will take it to `{base}`.\n\n"
        f"**Approve** turns that on for {item.workspace.name}: finished work is committed, "
        f"pushed to its `origin`, and opened as a pull request, starting with this. Merging "
        f"stays with you. **Reject** keeps this work local; you are asked again only when work "
        f"finishes on another branch. **Ignore** asks again in {ASK_AGAIN_AFTER.days} days."
    )


def _action(item: _Waiting) -> PreparedAction:
    return PreparedAction(
        tier=HumanActionTier.MANUAL,
        attempted=_BRANCHES + ", ".join(work.branch for work in item.work),
    )


def _answered_branches(session: Session, workspace: Workspace) -> set[str]:
    """The branches named by a card a person answered, while the answer stands."""
    named: set[str] = set()
    for card in _cards(session, workspace):
        if card.resolved_by == RESOLVED_BY_SWEEP or not answer_stands(card):
            continue
        action = PreparedAction.model_validate_json(card.tool_input_json)
        named.update(action.attempted.removeprefix(_BRANCHES).split(", "))
    return named


def _owes_a_card(session: Session, item: _Waiting) -> bool:
    if item.card is not None:
        return (
            item.card.impact != _message(item)
            or item.card.tool_input_json != _action(item).model_dump_json()
        )
    answered = _answered_branches(session, item.workspace)
    return any(work.branch not in answered for work in item.work)


def _file_or_refresh(session: Session, item: _Waiting) -> None:
    message, action = _message(item), _action(item)
    if item.card is not None:
        item.card.impact = message
        item.card.tool_input_json = action.model_dump_json()
        session.add(item.card)
        session.commit()
        return
    root = item.work[0].root
    card = file_card(
        session,
        root,
        title=card_title(item.workspace),
        level="medium",
        impact=message,
        action=action,
    )
    logger.info("%s publishes nothing; filed card %s", item.workspace.slug, card.id)
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=item.workspace.id,
        ticket_id=root.id,
        payload={"approval_id": card.id},
    )


def _outlived(session: Session, waiting: list[_Waiting], unknown: set[str]) -> list[Approval]:
    """Pending cards whose workspace has nothing unpublished any more."""
    settled = unknown | {item.workspace.id for item in waiting}
    cards = session.exec(
        select(Approval)
        .where(Approval.kind == ApprovalKind.HUMAN_ACTION)
        .where(Approval.status == ApprovalStatus.PENDING)
        .where(col(Approval.title).startswith(UNPUBLISHED_CARD_PREFIX))
    ).all()
    return [card for card in cards if card.workspace_id not in settled]


def _violations(session: Session) -> list[Violation]:
    waiting, unknown = _read(session)
    owed = [
        Violation(
            subject_id=item.workspace.id,
            ticket_id=item.work[0].root.id,
            entered_at=None,
            detail=f"{item.workspace.slug} publishes nothing, and no current card says so",
        )
        for item in waiting
        if _owes_a_card(session, item)
    ]
    outlived = [
        Violation(
            subject_id=card.id,
            ticket_id=card.ticket_id,
            entered_at=None,
            detail=f"{card.title!r} is still open, but nothing there waits to be published",
        )
        for card in _outlived(session, waiting, unknown)
    ]
    return owed + outlived


def _settle(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {violation.subject_id for violation in violations}
    # Re-read: publishing may have been turned on, or the card answered, since detection.
    waiting, unknown = _read(session)
    settled = 0
    for item in waiting:
        if item.workspace.id in wanted and _owes_a_card(session, item):
            _file_or_refresh(session, item)
            settled += 1
    for card in _outlived(session, waiting, unknown):
        root = session.get(Ticket, card.ticket_id) if card.ticket_id else None
        if card.id in wanted and root is not None:
            settled += len(
                close_cards(
                    session,
                    root,
                    card.title,
                    caller="unpublished_work_sweep._settle",
                    resolved_by=RESOLVED_BY_SWEEP,
                    payload={"reason": "nothing there waits to be published"},
                )
            )
    return settled


UNPUBLISHED_WORK_IS_CARDED = Invariant(
    name="unpublished_work_is_carded",
    ticket="lg-milestone-that-771",
    statement=(
        "every workspace that opens no PRs and holds finished work its base lacks has one inbox "
        "card saying so, unless a person answered it for those branches, and no such card "
        "outlives the wait"
    ),
    detect=_violations,
    repair=_settle,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 31),
    expected_because=(
        "a workspace starts on the default profile, which publishes nothing, so its first "
        "finished ticket always lands here; this pass is what files and closes the card"
    ),
)
