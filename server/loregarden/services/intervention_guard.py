"""A control-plane intervention a person resolves ends in its root-cause guard.

An operator clears a harness or landing block, and the next ticket meets the
same cause. Bug tickets carry fix coverage (`loregarden_record_fix_coverage`);
interventions carried nothing, so the cause a person had just worked around was
recorded nowhere a change could pick it up (lg-tickets-reach-2986).

So when a person resolves one, it is classified by the intervention metric
(`services.intervention_metric`, never re-derived here) and, when its cause is
one of `GUARDED_CAUSES`:

- linked to the open guard ticket already filed for the same cause, or
- when there is none, a bug is filed with the evidence, under the workspace's
  report-only "Intervention guards" milestone, and the intervention is linked
  to it in the same commit.

"The same cause" is the classified cause plus a signature (`approval_signature`,
`block_signature`). A guard ticket counts while it is open; once it closes, the
next intervention of that cause files a new one, because the guard it had did
not hold. A decision or a question never files anything: answering those is
the operator's job, not a defect.

Each link is a row (`InterventionGuardLink`), so a guard's attach count is the
number of rows naming it, read back by `guard_summary` onto the ticket's brief.

Who counts as "a person" is decided by the callers: the inbox and the operator
relay for approvals (`resolved_by_a_person`), and a requeue or a state edit from
outside a supervised run for blocks.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import (
    GUARDED_CAUSES,
    Approval,
    ApprovalKind,
    BlockKind,
    DomainEvent,
    EventType,
    GuardLinkOutcome,
    InterventionCause,
    InterventionGuardLink,
    InterventionSource,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.intervention_metric import (
    block_kind_cause,
    card_prefix,
    classify_approval,
    resolved_by_a_person,
)
from loregarden.services.tickets.ticket_ids import resolve as resolve_ticket_id
from loregarden.services.tickets.ticket_service import TicketService
from pydantic import BaseModel
from sqlmodel import Session, col, func, select

logger = logging.getLogger(__name__)

#: The report-only parent every guard bug in a workspace is filed under.
MILESTONE_LEGACY_ID = "intervention-guards"
#: `created_by` on what this module files, so a guard bug says where it came from.
GUARD_CREATED_BY = "intervention_guard"

#: How much of a reason a signature keeps; enough to tell causes apart.
_SIGNATURE_TEXT_CHARS = 120
#: How many of a guard's latest interventions its brief lists.
_RECENT_LISTED = 5

#: One lookup-then-file at a time, so two people resolving the same cause at
#: once attach to one guard rather than filing two.
# ceiling: one process — upgrade: a guards table with a unique (workspace, cause, signature) row
_GUARD_LOCK = threading.Lock()

#: Spans of a reason that differ between occurrences of one cause, masked in
#: order: quoted text, paths, ticket ids, hex ids, then any remaining number.
_VOLATILE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"`[^`]*`|'[^']*'|\"[^\"]*\""), "<q>"),
    (re.compile(r"\S*/\S*"), "<path>"),
    (re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d+\b"), "<ticket>"),
    (re.compile(r"\b[0-9a-f]{7,}\b"), "<id>"),
    (re.compile(r"\d+"), "#"),
)


@dataclass(frozen=True)
class BlockSnapshot:
    """A ticket's block as it stood before a person cleared it.

    Taken before the write, because a requeue or a state edit clears
    `block_kind` and `blocking_issues` in the same commit that unblocks.
    """

    ticket_id: str
    block_kind: BlockKind | None
    reason: str
    revision: int


class GuardLinkResult(BaseModel):
    """What resolving one intervention did about its guard."""

    outcome: GuardLinkOutcome
    cause: InterventionCause | None = None
    guard_ticket_id: str = ""
    guard_external_id: str = ""
    #: Interventions linked to that guard, this one included.
    attach_count: int = 0
    #: Why the guard could not be filed, on `FAILED`.
    error: str = ""


@dataclass(frozen=True)
class _Resolved:
    workspace_id: str
    ticket_id: str | None
    cause: InterventionCause
    signature: str
    source: InterventionSource
    record_id: str
    detail: str


def snapshot_block(ticket: Ticket) -> BlockSnapshot | None:
    """The block a person is about to clear, or None when the ticket is not blocked."""
    if ticket.state is not TicketState.BLOCKED:
        return None
    return BlockSnapshot(
        ticket_id=ticket.id,
        block_kind=ticket.block_kind,
        reason=ticket.blocking_issues,
        revision=ticket.revision,
    )


def text_shape(text: str) -> str:
    """The first line of ``text`` with the parts that vary per occurrence masked.

    Keeps "Lease expired for run <id> after # minutes" one cause however many
    runs it hits.
    """
    # Two causes whose reasons share a masked first line merge into one guard, and one cause
    # whose wording varies past these masks files a guard per wording.
    # ceiling: 120 characters of one masked line decide "same cause" — upgrade: the block's writer records a cause code beside block_kind
    first = text.strip().splitlines()[0] if text.strip() else ""
    for pattern, mask in _VOLATILE:
        first = pattern.sub(mask, first)
    return " ".join(first.split())[:_SIGNATURE_TEXT_CHARS]


def approval_signature(approval: Approval) -> str:
    """What makes two cards of one cause the same root cause.

    A park names the check that parked it, a rework pause the stage whose loop
    paused, and a human-action card its writer's prefix plus the rest of its
    title, masked (the merge queue's prefix alone covers every way it stops).
    """
    kind = approval.kind.value
    if approval.kind is ApprovalKind.STAGE_PARK:
        return f"{kind}:{approval.tool_name}"
    if approval.kind is ApprovalKind.REWORK_PAUSE:
        return f"{kind}:{approval.stage_key}"
    prefix = card_prefix(approval)
    rest = text_shape(approval.title.removeprefix(prefix))
    return f"{kind}:{prefix.strip()}:{rest}"


def block_signature(snapshot: BlockSnapshot) -> str:
    """A block's kind plus the shape of its reason."""
    kind = snapshot.block_kind.value if snapshot.block_kind else ""
    return f"block:{kind}:{text_shape(snapshot.reason)}"


def guard_resolved_approval(session: Session, approval: Approval) -> GuardLinkResult:
    """Link a card a person resolved to its cause's guard, filing one when there is none."""
    cause = classify_approval(approval)
    if not resolved_by_a_person(approval):
        # The control plane settled it, so nobody intervened.
        return GuardLinkResult(outcome=GuardLinkOutcome.NOT_GUARDED, cause=cause)
    return _link(
        session,
        _Resolved(
            workspace_id=approval.workspace_id,
            ticket_id=approval.ticket_id,
            cause=cause,
            signature=approval_signature(approval),
            source=InterventionSource.APPROVAL,
            record_id=approval.id,
            detail=f"{approval.kind.value}: {approval.title}",
        ),
    )


def guard_cleared_block(session: Session, ticket: Ticket, before: BlockSnapshot) -> GuardLinkResult:
    """Link a block a person cleared to its cause's guard, filing one when there is none.

    A block whose kind was never recorded has no cause to guard
    (`UNRECORDED_BLOCK`), and a rollup block (`TICKETS`) was never a person's.
    """
    cause = (
        block_kind_cause(before.block_kind)
        if before.block_kind is not None
        else InterventionCause.UNRECORDED_BLOCK
    )
    if cause is None:
        return GuardLinkResult(outcome=GuardLinkOutcome.NOT_GUARDED)
    kind = before.block_kind.value if before.block_kind else "kind unrecorded"
    return _link(
        session,
        _Resolved(
            workspace_id=ticket.workspace_id or "",
            ticket_id=ticket.id,
            cause=cause,
            signature=block_signature(before),
            source=InterventionSource.BLOCK,
            record_id=_block_record_id(session, before),
            detail=f"blocked ({kind}): {before.reason}",
        ),
    )


def _block_record_id(session: Session, before: BlockSnapshot) -> str:
    """The state change that entered the block, as the metric names it; else the revision.

    The fallback covers a block entered by a writer that logged no state change
    (`ticket_state_service.choose(emit=False)`): still one id per block.
    """
    entries = session.exec(
        select(DomainEvent)
        .where(
            DomainEvent.ticket_id == before.ticket_id,
            DomainEvent.type == EventType.TICKET_STATE_CHANGED,
            col(DomainEvent.payload_json).contains(f'"state": "{TicketState.BLOCKED.value}"'),
        )
        .order_by(col(DomainEvent.created_at).desc())
    ).first()
    return entries.id if entries is not None else f"block:{before.ticket_id}@{before.revision}"


def _link(session: Session, resolved: _Resolved) -> GuardLinkResult:
    if resolved.cause not in GUARDED_CAUSES:
        return GuardLinkResult(outcome=GuardLinkOutcome.NOT_GUARDED, cause=resolved.cause)
    with _GUARD_LOCK:
        existing = session.exec(
            select(InterventionGuardLink).where(
                InterventionGuardLink.record_id == resolved.record_id
            )
        ).first()
        if existing is not None:
            return _result(session, GuardLinkOutcome.ALREADY_LINKED, resolved, existing)
        guard = _open_guard(session, resolved)
        if guard is not None:
            link = _new_link(resolved, guard.id, filed_guard=False)
            session.add(link)
            session.commit()
            return _result(session, GuardLinkOutcome.ATTACHED, resolved, link)
        return _file_guard(session, resolved)


def _open_guard(session: Session, resolved: _Resolved) -> Ticket | None:
    """The newest open ticket an earlier intervention of this cause was linked to."""
    return session.exec(
        select(Ticket)
        .join(InterventionGuardLink, col(InterventionGuardLink.guard_ticket_id) == col(Ticket.id))
        .where(
            InterventionGuardLink.workspace_id == resolved.workspace_id,
            InterventionGuardLink.cause == resolved.cause,
            InterventionGuardLink.signature == resolved.signature,
            col(Ticket.state).not_in(CLOSED_TICKET_STATES),
        )
        .order_by(col(InterventionGuardLink.created_at).desc())
    ).first()


def _new_link(resolved: _Resolved, guard_id: str, *, filed_guard: bool) -> InterventionGuardLink:
    return InterventionGuardLink(
        workspace_id=resolved.workspace_id,
        guard_ticket_id=guard_id,
        ticket_id=resolved.ticket_id,
        cause=resolved.cause,
        signature=resolved.signature,
        source=resolved.source,
        record_id=resolved.record_id,
        detail=resolved.detail,
        filed_guard=filed_guard,
    )


def _file_guard(session: Session, resolved: _Resolved) -> GuardLinkResult:
    """File the bug and its first link in one commit, or say why it could not be filed.

    The person's resolution has already committed by the time this runs, so a
    refusal is not raised back at them: it is logged at warning and returned
    as `FAILED`, and the next intervention of the cause tries again.
    """
    workspace = session.get(Workspace, resolved.workspace_id)
    if workspace is None:
        return _failed(resolved, f"workspace {resolved.workspace_id} not found")
    link: list[InterventionGuardLink] = []

    def _first_link(bug: Ticket) -> None:
        link.append(_new_link(resolved, bug.id, filed_guard=True))
        session.add(link[0])

    try:
        milestone = ensure_guard_milestone(session, workspace)
        TicketService(session).create_ticket(
            workspace_slug=workspace.slug,
            title=_guard_title(resolved),
            work_item_type=WorkItemType.BUG,
            parent_ticket_id=milestone.id,
            description=_guard_description(session, resolved),
            acceptance_criteria=_guard_criteria(resolved),
            created_by=GUARD_CREATED_BY,
            on_insert=_first_link,
        )
    except ValueError as refused:
        return _failed(resolved, str(refused))
    return _result(session, GuardLinkOutcome.FILED, resolved, link[0])


def _failed(resolved: _Resolved, error: str) -> GuardLinkResult:
    logger.warning(
        "intervention guard: no guard filed for %s intervention %s (%s): %s",
        resolved.cause.value,
        resolved.record_id,
        resolved.signature,
        error,
    )
    return GuardLinkResult(outcome=GuardLinkOutcome.FAILED, cause=resolved.cause, error=error)


def ensure_guard_milestone(session: Session, workspace: Workspace) -> Ticket:
    """The workspace's report-only "Intervention guards" milestone, created on first use."""
    existing = resolve_ticket_id(session, MILESTONE_LEGACY_ID, workspace_id=workspace.id)
    if existing is not None:
        return existing
    milestone = TicketService(session).create_ticket(
        workspace_slug=workspace.slug,
        title="Intervention guards",
        work_item_type=WorkItemType.MILESTONE,
        description=(
            "Parent for the bugs filed when a person resolves a harness, landing or routing "
            "intervention (services.intervention_guard). Each child guards one cause; its "
            "brief lists the interventions attached to it. Not driven itself."
        ),
        external_id=MILESTONE_LEGACY_ID,
        created_by=GUARD_CREATED_BY,
    )
    milestone.workflow_disabled = True
    session.add(milestone)
    session.commit()
    session.refresh(milestone)
    return milestone


def _guard_title(resolved: _Resolved) -> str:
    return f"Guard against {resolved.cause.value} interventions: {resolved.signature}"[:200]


def _guard_criteria(resolved: _Resolved) -> list[str]:
    return [
        "The state in this ticket's evidence is either unreachable or repaired without a "
        f"person, so it raises no {resolved.cause.value} intervention.",
        "A test reproduces that state and fails without the change.",
    ]


def _guard_description(session: Session, resolved: _Resolved) -> str:
    ticket = session.get(Ticket, resolved.ticket_id) if resolved.ticket_id else None
    on = f"{ticket.external_id} ({ticket.id})" if ticket else "no ticket"
    return "\n".join(
        [
            f"A person had to resolve a {resolved.cause.value} intervention, and nothing "
            "guards against its cause yet. Find why the control plane reached this state and "
            "make it unreachable, or repair it without a person.",
            "",
            "Evidence (the intervention that filed this):",
            f"- cause: {resolved.cause.value}",
            f"- signature: {resolved.signature}",
            f"- source: {resolved.source.value} {resolved.record_id}",
            f"- on: {on}",
            f"- detail: {resolved.detail}",
            "",
            "Later interventions with the same cause attach here rather than filing again; "
            "loregarden_get_ticket lists them under `intervention_guard` with their count.",
        ]
    )


def _attach_count(session: Session, guard_ticket_id: str) -> int:
    return session.exec(
        select(func.count())
        .select_from(InterventionGuardLink)
        .where(InterventionGuardLink.guard_ticket_id == guard_ticket_id)
    ).one()


def _result(
    session: Session, outcome: GuardLinkOutcome, resolved: _Resolved, link: InterventionGuardLink
) -> GuardLinkResult:
    guard = session.get(Ticket, link.guard_ticket_id)
    return GuardLinkResult(
        outcome=outcome,
        cause=resolved.cause,
        guard_ticket_id=link.guard_ticket_id,
        guard_external_id=guard.external_id if guard else "",
        attach_count=_attach_count(session, link.guard_ticket_id),
    )


class AttachedIntervention(BaseModel):
    record_id: str
    source: InterventionSource
    ticket_external_id: str
    detail: str
    at: datetime


class GuardSummary(BaseModel):
    """The interventions attached to a guard ticket, for its brief."""

    cause: InterventionCause
    signature: str
    attach_count: int
    last_attached_at: datetime
    recent: list[AttachedIntervention]


def guard_summary(session: Session, ticket: Ticket) -> dict[str, object]:
    """``intervention_guard`` for a ticket's brief: None unless interventions attach to it."""
    links = session.exec(
        select(InterventionGuardLink)
        .where(InterventionGuardLink.guard_ticket_id == ticket.id)
        .order_by(col(InterventionGuardLink.created_at).desc())
    ).all()
    if not links:
        return {"intervention_guard": None}
    on_ids = {link.ticket_id for link in links[:_RECENT_LISTED] if link.ticket_id}
    external = {
        t.id: t.external_id
        for t in session.exec(select(Ticket).where(col(Ticket.id).in_(on_ids))).all()
    }
    newest = links[0]
    summary = GuardSummary(
        cause=newest.cause,
        signature=newest.signature,
        attach_count=len(links),
        last_attached_at=newest.created_at,
        recent=[
            AttachedIntervention(
                record_id=link.record_id,
                source=link.source,
                ticket_external_id=external.get(link.ticket_id or "", ""),
                detail=link.detail,
                at=link.created_at,
            )
            for link in links[:_RECENT_LISTED]
        ],
    )
    return {"intervention_guard": summary.model_dump(mode="json")}
