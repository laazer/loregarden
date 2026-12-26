"""Where a merge queue entry that stopped is reported, so it is never only logged.

An entry that fails, times out or is refused leaves the queue — the candidate
behind it must not wait on it — and its reason goes on the ticket as an inbox
card naming the PR, the reason and the command that retries it. The card
closes when the entry merges, or when its PR is retried or queued again
(`merge_queue_cards.close_card`).

A stop someone else is already on gets no card yet. A tree's red checks,
conflict or unanswered network call is the machine's to repair or retry first
(`landing_holds`), and `landing_repairs` files the card once it is out of
moves. A red on a PR admitted by number is its author's: the queue comments on
the PR, and `merge_queue_author_grace` files the card if it is still stopped
an hour later. Before this, 61 of 72 such cards in two weeks were closed by the
author queueing again, after 13 minutes on median.

A conflict only a person can resolve also gets a durable artifact: a bug
ticket naming the PR, the base, the conflicted paths and git's words, whose
external id the entry records (`artifact_ref`). While that ticket is open
every cycle reports the blocked state again — the first report at warning,
with the card, and every later one at info naming the artifact — so the
alert neither repeats at full severity forever nor goes silent. The entry
retries itself once that ticket is done (`merge_queue_loop`).
"""

from __future__ import annotations

import json
import logging

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    VALID_HIERARCHY,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    HumanActionTier,
    LandingHoldAction,
    LandingHoldSource,
    MergeQueueEntry,
    MergeQueueStopReason,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.landing_holds import LandingFailure, hold, person_needed
from loregarden.services.merge_queue_cards import (
    RESOLVED_BY_QUEUE,
    pending_cards,
    queue_card_title,
)
from loregarden.services.merge_queue_stop_reasons import stop_policy
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


def retry_command(entry: MergeQueueEntry) -> str:
    return (
        "./scripts/loregarden-cli.sh mcp call loregarden_dequeue_merge "
        f"entry_id={entry.id} action=retry"
    )


class MergeQueueStopCard(PreparedAction):
    """A stopped entry's card payload: the prepared action plus its coded reason.

    A subclass, so `approval_views` still reads it as the `PreparedAction` it is,
    and the reason stays machine-readable rather than a phrase in ``impact``.
    """

    stop_reason: MergeQueueStopReason


#: Stops that judged the change: what the repair agent, or the PR's author, answers.
CHANGE_AT_FAULT = frozenset(
    {
        MergeQueueStopReason.CHECKS_FAILED,
        MergeQueueStopReason.FLAKY_CHECK_FAILED,
        MergeQueueStopReason.CONFLICT,
    }
)
#: Stops that judged nothing, which the same entry may pass on another go.
NOTHING_JUDGED = frozenset(
    {
        MergeQueueStopReason.CHECKS_TIMED_OUT,
        MergeQueueStopReason.BASE_FETCH_FAILED,
        MergeQueueStopReason.MERGE_UNANSWERED,
        MergeQueueStopReason.ATTEMPTS_EXHAUSTED,
    }
)


def report_stopped(
    session: Session, entry: MergeQueueEntry, reason: MergeQueueStopReason
) -> Approval | None:
    """Hand a stop to whoever can act on it; a card, returned, only when that is a person."""
    root = session.get(Ticket, entry.ticket_id) if entry.ticket_id else None
    if root is None:
        if reason in CHANGE_AT_FAULT:
            logger.warning(
                "Merge queue: PR #%s stopped (%s); its author has been told on the PR, and a "
                "card follows if it is not queued again: %s",
                entry.pr_number,
                reason.value,
                entry.detail,
            )
            return None
        return file_stopped_card(session, entry, reason)
    failure = _landing_failure(entry, reason)
    workspace = session.get(Workspace, entry.workspace_id)
    if failure is None or workspace is None:
        return file_stopped_card(session, entry, reason)
    needs_person = hold(session, workspace, root, failure)
    if not needs_person:
        return None
    return file_stopped_card(session, entry, reason, automatic=needs_person)


def _landing_failure(entry: MergeQueueEntry, reason: MergeQueueStopReason) -> LandingFailure | None:
    """The stop as the machine would take it on, or None when it has no move on it."""
    if not entry.source_branch or reason not in CHANGE_AT_FAULT | NOTHING_JUDGED:
        return None
    judged = reason in CHANGE_AT_FAULT
    conflict = reason is MergeQueueStopReason.CONFLICT
    return LandingFailure(
        source=LandingHoldSource.MERGE_QUEUE,
        action=LandingHoldAction.REPAIR if judged else LandingHoldAction.RETRY,
        branch=entry.source_branch,
        tip=entry.head_sha,
        detail=entry.detail,
        failing=f"{entry.detail}\n\n{entry.log_tail}".strip() if judged and not conflict else "",
        files=tuple(entry.conflicted_files()) if conflict else (),
        entry_id=entry.id,
    )


def file_stopped_card(
    session: Session, entry: MergeQueueEntry, reason: MergeQueueStopReason, *, automatic: str = ""
) -> Approval:
    """File the card for an entry that left the queue unmerged, or refresh the open one.

    ``automatic`` is what the machine tried first and why it stopped.
    """
    action_text = stop_policy(reason).action
    impact = (
        f"**Why:** `{reason.value}`. PR #{entry.pr_number} ({entry.pr_url or 'no URL'}) left "
        f"the merge queue {entry.state.value}: {entry.detail}\n\n**What to do:** {action_text}"
    )
    if automatic:
        impact += f"\n\n**Tried first:** {automatic}"
    if entry.auto_retries:
        impact += f"\n\nThe queue retried it automatically {entry.auto_retries} time(s) first."
    if entry.artifact_ref:
        impact += (
            f"\n\nResolve it through {entry.artifact_ref}; the entry retries once that is done."
        )
    if entry.log_tail:
        impact += f"\n\nFailing log tail:\n\n{entry.log_tail[-4000:]}"
    action = MergeQueueStopCard(
        tier=HumanActionTier.MANUAL,
        attempted=f"Landed PR #{entry.pr_number} through the merge queue."
        + (f" Retried {entry.auto_retries} time(s) automatically." if entry.auto_retries else ""),
        command=retry_command(entry),
        stop_reason=reason,
    )
    checklist = json.dumps([action_text, f"Then retry: {action.command}"])
    logger.warning(
        "Merge queue: PR #%s left the queue %s (%s): %s",
        entry.pr_number,
        entry.state.value,
        reason.value,
        entry.detail,
    )
    existing = pending_cards(session, entry)
    if existing:
        card = existing[0]
        if card.impact != impact:
            card.impact = impact
            card.tool_input_json = action.model_dump_json()
            card.checklist_json = checklist
            session.add(card)
            session.commit()
        return card
    card = Approval(
        ticket_id=entry.ticket_id,
        workspace_id=entry.workspace_id,
        kind=ApprovalKind.HUMAN_ACTION,
        title=queue_card_title(entry),
        level="high",
        impact=impact,
        tool_name=action.command,
        tool_input_json=action.model_dump_json(),
        checklist_json=checklist,
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=entry.workspace_id,
        ticket_id=entry.ticket_id,
        payload={
            "approval_id": card.id,
            "merge_queue_entry": entry.id,
            "stop_reason": reason.value,
        },
    )
    return card


def file_conflict_artifact(
    session: Session, entry: MergeQueueEntry, ticket: Ticket
) -> Ticket | None:
    """The bug ticket the staging conflict is resolved through; None when none can hold it.

    Filed under the nearest of ``ticket`` and its ancestors that may contain a
    bug — the tree's root, for a tree — because that is where the fix lands:
    the root's children land on its integration branch, which is the branch
    that must take the base. It also reopens a finished root, which is honest:
    the tree has not reached the base. A ticket with no such ancestor gets no
    artifact, and the card filed for the entry is the record.

    None too while a repair turn may still resolve it: a ticket for work the
    machine is about to do outlives it as a stale backlog item.
    `landing_repairs` files it once no turn is left.
    """
    workspace = session.get(Workspace, entry.workspace_id)
    if (
        workspace is not None
        and entry.source_branch
        and not person_needed(session, workspace, ticket, branch_sha=entry.head_sha)
    ):
        return None
    parent = _bug_holder(session, ticket)
    if parent is None:
        logger.warning(
            "Merge queue: no ticket above %s can hold a conflict bug; PR #%s's card is the record",
            ticket.external_id,
            entry.pr_number,
        )
        return None
    workspace_slug = workspace.slug if workspace else None
    try:
        return _create_artifact(session, entry, ticket, parent, workspace_slug)
    except ValueError:
        # The card is the alternate record and carries the same paths and
        # git's words; the warning says why there is no ticket beside it.
        logger.exception(
            "Merge queue: could not file a conflict ticket for PR #%s under %s",
            entry.pr_number,
            parent.external_id,
        )
        session.rollback()
        return None


def _create_artifact(
    session: Session,
    entry: MergeQueueEntry,
    ticket: Ticket,
    parent: Ticket,
    workspace_slug: str | None,
) -> Ticket:
    return TicketService(session).create_ticket(
        workspace_slug=workspace_slug,
        title=f"Resolve {entry.source_branch or 'the tree'}'s conflict with {entry.base_branch} "
        f"(PR #{entry.pr_number})",
        work_item_type=WorkItemType.BUG,
        parent_ticket_id=parent.id,
        description="\n".join(
            [
                f"The merge queue could not stage PR #{entry.pr_number} ({entry.pr_url}) for "
                f"{ticket.external_id}: merging {entry.head_sha[:12]} onto "
                f"{entry.base_branch} conflicts.",
                "",
                "Conflicted paths:",
                *[f"- `{path}`" for path in entry.conflicted_files()],
                "",
                "git said:",
                "",
                "```",
                entry.detail[-3000:],
                "```",
                "",
                f"Resolve it on `{entry.source_branch}` (merge `{entry.base_branch}` into it), "
                "then mark this done; the queue entry retries on its own. A new landing on the "
                "branch republishes and re-queues it as well.",
            ]
        ),
        acceptance_criteria=[
            f"{entry.source_branch} merges {entry.base_branch} cleanly",
            f"PR #{entry.pr_number} lands through the merge queue",
        ],
        priority=1,
        created_by=RESOLVED_BY_QUEUE,
    )


def _bug_holder(session: Session, ticket: Ticket) -> Ticket | None:
    current: Ticket | None = ticket
    while current is not None:
        if WorkItemType.BUG in VALID_HIERARCHY.get(current.work_item_type, []):
            return current
        current = (
            session.get(Ticket, current.parent_ticket_id) if current.parent_ticket_id else None
        )
    return None


def artifact_open(session: Session, entry: MergeQueueEntry) -> bool | None:
    """Whether the entry's conflict ticket is still open; None when it names none."""
    if not entry.artifact_ref:
        return None
    ticket = session.exec(
        select(Ticket).where(
            Ticket.workspace_id == entry.workspace_id, Ticket.external_id == entry.artifact_ref
        )
    ).first()
    if ticket is None:
        # Deleted by hand: nothing remains to resolve through, so it is not
        # open — and the retry that follows re-surfaces the conflict if it
        # still stands.
        logger.warning(
            "Merge queue: PR #%s's conflict ticket %s no longer exists",
            entry.pr_number,
            entry.artifact_ref,
        )
        return False
    return ticket.state not in CLOSED_TICKET_STATES


def report_still_blocked(entry: MergeQueueEntry) -> None:
    """The reminder every later cycle gives: info, naming the artifact."""
    logger.info(
        "Merge queue: PR #%s still blocked on conflict ticket %s (%s)",
        entry.pr_number,
        entry.artifact_ref,
        ", ".join(entry.conflicted_files()) or "no paths recorded",
    )
