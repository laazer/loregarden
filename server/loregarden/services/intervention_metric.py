"""How much hand-holding finished tickets needed: operator interventions, by cause, per day.

An intervention is a moment a person had to act for a ticket to move. Two
records hold them:

- **Approvals** a person was asked to resolve. A row its resolver names
  (`resolved_by`: autopilot, automation, the merge queue, a sweep) was settled
  by the control plane and is not counted; an empty `resolved_by` is a person
  in the inbox, and so is `RESOLVED_BY_RELAY` (the operator, answering in chat).
  Pending and ignored rows count: a person was asked either way.
- **Blocks** that outlived the control plane's own repair. A ticket entering
  `blocked` (not by the parent rollup, which only mirrors a child) counts when
  the block stood for `REPAIR_GRACE` or longer and no approval was filed for
  the ticket alongside it (that approval is already counted).

Each is given one cause. Anything that maps to no cause is counted as
UNCLASSIFIED and listed, never dropped: a total that silently shrinks would
read as progress.

**Only one of those two sources can tell a person from the harness, and the
headline count is built from that one alone.** An approval NAMES its resolver,
so an empty `resolved_by` really is a person in the inbox. A block episode names
nothing of the kind: `actor` is the writing process, not whoever ended the
block. Measured over all 4,946 `TicketStateChanged` events, the 595 non-rollup
block episodes that ended carry actor `workflow` 455, empty 134, `agent` 3 and
`merge_queue` 3 on the ENDING event — not one names a person. So block-sourced
rows are UNATTRIBUTABLE (`InterventionAttribution`): they stay in the window,
they are reported as their own number naming the record type they came from and
why it cannot distinguish, and they are not summed into the headline. A caller
asking for a count restricted to that source is REFUSED rather than handed a
number with a caveat somewhere else. Measured over the 30 days to 2026-12-16,
this is 442 attributable approvals against 231 unattributable block episodes, so
the headline falls about a third — deliberately, and that fall is not the
workspace improving.

Read-only. The hand count of 2026-12-04 (30 days, ~300 finished tickets) that
motivated it is recorded on lg-tickets-reach-2968; the attribution split is
lg-carry-product-896.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    BlockKind,
    DomainEvent,
    EventType,
    InterventionAttribution,
    InterventionCause,
    InterventionSource,
    OrchestratorDecision,
    Ticket,
    TicketState,
    Workspace,
    utcnow,
)
from loregarden.services.integration_conflict_card import CONFLICT_CARD_PREFIX
from loregarden.services.merge_queue_cards import QUEUE_CARD_PREFIX
from loregarden.services.operator_relay_record import RESOLVED_BY_RELAY
from loregarden.services.orchestration_callbacks import HUMAN_ACTION_TITLE_PREFIX
from loregarden.services.publish_cards import PUBLISH_CARD_PREFIX
from loregarden.services.reference_survey.inbox import (
    CLONE_FAILED_TITLE_PREFIX,
    LICENCE_REFUSED_TITLE_PREFIX,
)
from loregarden.services.reference_survey.queue import ADMISSION_TITLE_PREFIX
from loregarden.services.tree_merge_cards import MERGE_CARD_PREFIX
from loregarden.services.tree_ux_section import MISSING_UX_CARD_PREFIX
from loregarden.services.unpublished_work import UNPUBLISHED_CARD_PREFIX
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, col, select

#: A block cleared sooner than this was the control plane's own repair (a gate
#: autofix, a retry). Measured 2026-12-04 over 30 days: 196 of 360 non-rollup
#: blocks cleared in under 10 minutes, every one by the workflow.
#:
#: It does NOT follow that a block standing longer was a person's. This line
#: once promised "record who ended a block on the event that ends it" as the
#: upgrade that would settle it; that upgrade is FALSIFIED, not pending — across
#: all 595 non-rollup block episodes that ended, no ending event names a person,
#: so a column for the ender would record nothing. Standing past the grace says
#: the control plane did not clear it, and nothing more. That is why a
#: block-sourced row is `UNATTRIBUTABLE` rather than counted as a person's.
# ceiling: 10 minutes of wall clock standing in for "the control plane repaired it" — upgrade: have each self-repair path stamp the state change it writes, so a repair is read off its own record instead of off a duration
REPAIR_GRACE = timedelta(minutes=10)

#: An approval filed this close to a block is that block's card; the block is
#: not counted a second time.
CARD_PAIRING = timedelta(minutes=2)

#: Before 2026-12-04 the post-run design-plan sign-off left `resolved_by`
#: empty, so those automatic approvals read as a person's. Its history entry
#: (`APPROVED_DESIGN_PLAN`) is written in the same pass, within this window.
LEGACY_SIGN_OFF_WINDOW = timedelta(seconds=60)

_ROLLUP_ACTOR = (
    "rollup"  # py-org: allow-string - ticket_rollup's actor literal, not a vocabulary we type
)

_KIND_CAUSES: dict[ApprovalKind, InterventionCause] = {
    ApprovalKind.WORKFLOW_GATE: InterventionCause.GATE,
    ApprovalKind.BLOCK_DECISION: InterventionCause.DECISION,
    ApprovalKind.OPERATOR_QUESTION: InterventionCause.QUESTION,
    ApprovalKind.CLI_QUESTION: InterventionCause.QUESTION,
    ApprovalKind.CLI_PERMISSION: InterventionCause.PERMISSION,
    ApprovalKind.REWORK_PAUSE: InterventionCause.ROUTING,
}

#: `STAGE_PARK` rows carry the check that parked them in `tool_name`.
_SIBLING_OVERLAP_PARK = "sibling_overlap"  # py-org: allow-string - stage_parking's check id

#: Human-action cards are told apart by the title prefix their writer composes;
#: each prefix is the writer's own constant.
_HUMAN_ACTION_PREFIXES: tuple[tuple[str, InterventionCause], ...] = (
    (QUEUE_CARD_PREFIX, InterventionCause.LANDING),
    (CONFLICT_CARD_PREFIX, InterventionCause.LANDING),
    (PUBLISH_CARD_PREFIX, InterventionCause.LANDING),
    (MERGE_CARD_PREFIX, InterventionCause.LANDING),
    (UNPUBLISHED_CARD_PREFIX, InterventionCause.LANDING),
    (MISSING_UX_CARD_PREFIX, InterventionCause.GATE),
    (ADMISSION_TITLE_PREFIX, InterventionCause.PERMISSION),
    (CLONE_FAILED_TITLE_PREFIX, InterventionCause.HARNESS),
    (LICENCE_REFUSED_TITLE_PREFIX, InterventionCause.DECISION),
    (HUMAN_ACTION_TITLE_PREFIX, InterventionCause.HUMAN_WORK),
)

_BLOCK_CAUSES: dict[BlockKind, InterventionCause] = {
    BlockKind.HARNESS: InterventionCause.HARNESS,
    BlockKind.WORK: InterventionCause.WORK,
    BlockKind.DECISION: InterventionCause.DECISION,
    BlockKind.HUMAN_ACTION: InterventionCause.HUMAN_WORK,
    BlockKind.CONFLICT: InterventionCause.LANDING,
    BlockKind.ANSWERS: InterventionCause.QUESTION,
}


class _BlockPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    state: TicketState | None = None
    actor: str = ""
    block_kind: BlockKind | None = None


class _DecisionPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision: str = ""
    stage_key: str = ""


@dataclass(frozen=True)
class Intervention:
    ticket_id: str | None
    at: datetime
    cause: InterventionCause
    source: InterventionSource
    #: Whether the record it came from can tell a person from the harness. The
    #: headline count is the `PERSON` rows; everything else is reported beside
    #: it rather than dropped out of the window.
    attribution: InterventionAttribution
    #: The approval or the state-change event it was read from.
    record_id: str
    detail: str


class CauseCount(BaseModel):
    cause: InterventionCause
    count: int


class DayRow(BaseModel):
    day: date
    finished: int
    interventions: int
    by_cause: list[CauseCount]


class TicketRow(BaseModel):
    external_id: str
    title: str
    interventions: int
    by_cause: list[CauseCount]


class UnattributableRow(BaseModel):
    """One source whose records cannot tell a person from the harness, and its count.

    Named and counted, never dropped and never summed into the headline: a count
    that silently shrinks reads as progress, which is the failure shape this
    whole change is about. The `reason` is the point of the row — a source
    excluded with no stated reason reads as an oversight rather than a decision.
    """

    source: InterventionSource
    count: int
    reason: str


class UnclassifiedRow(BaseModel):
    record_id: str
    source: InterventionSource
    ticket_external_id: str
    detail: str


class InterventionReport(BaseModel):
    workspace_slug: str
    days: int
    since: datetime
    until: datetime
    finished_tickets: int
    interventions: int
    #: None when nothing finished: a ratio over zero is not zero.
    per_finished_ticket: float | None
    by_cause: list[CauseCount]
    #: Approvals settled by the control plane, left out of the count.
    automatic_excluded: int
    #: Blocks the control plane cleared within REPAIR_GRACE, left out.
    blocks_self_repaired: int
    #: Rows whose source cannot attribute them, by source, with why. Not part
    #: of `interventions` and never silently absent from the report.
    unattributable: list[UnattributableRow]
    daily: list[DayRow]
    top_tickets: list[TicketRow]
    unclassified: list[UnclassifiedRow]


def classify_approval(approval: Approval) -> InterventionCause:
    """The cause a person-facing approval stands for."""
    if approval.kind is ApprovalKind.STAGE_PARK:
        if approval.tool_name == _SIBLING_OVERLAP_PARK:
            return InterventionCause.OVERLAP
        return InterventionCause.ROUTING
    if approval.kind is ApprovalKind.HUMAN_ACTION:
        for prefix, cause in _HUMAN_ACTION_PREFIXES:
            if approval.title.startswith(prefix):
                return cause
        return InterventionCause.UNCLASSIFIED
    return _KIND_CAUSES.get(approval.kind, InterventionCause.UNCLASSIFIED)


def card_prefix(approval: Approval) -> str:
    """The writer's title prefix a human-action card was classified by, or ""."""
    if approval.kind is not ApprovalKind.HUMAN_ACTION:
        return ""
    return next((p for p, _ in _HUMAN_ACTION_PREFIXES if approval.title.startswith(p)), "")


def block_kind_cause(kind: BlockKind) -> InterventionCause | None:
    """The cause a block of ``kind`` stands for; None for `TICKETS`, never a person's."""
    if kind is BlockKind.TICKETS:
        return None
    return _BLOCK_CAUSES.get(kind, InterventionCause.UNCLASSIFIED)


def resolved_by_a_person(approval: Approval) -> bool:
    """Whether a person settled it: in the inbox (no resolver named) or through the relay."""
    return not approval.resolved_by or approval.resolved_by == RESOLVED_BY_RELAY


def attribute_approval(approval: Approval) -> InterventionAttribution:
    """Who an approval row says acted. Never `UNATTRIBUTABLE`: the row names its resolver.

    `resolved_by_a_person`'s answer, read as an attribution rather than as a
    second rule beside it — one function decides, and the exclusion below is
    that function's answer rather than a second spelling of it.
    """
    if resolved_by_a_person(approval):
        return InterventionAttribution.PERSON
    return InterventionAttribution.CONTROL_PLANE


def _legacy_design_sign_offs(session: Session, approvals: list[Approval]) -> set[str]:
    """Gates the post-run design-plan sign-off approved without naming itself."""
    candidates = [
        a
        for a in approvals
        if a.kind is ApprovalKind.WORKFLOW_GATE
        and not a.resolved_by
        and a.resolved_at is not None
        and a.ticket_id is not None
    ]
    if not candidates:
        return set()
    events = session.exec(
        select(DomainEvent).where(
            DomainEvent.type == EventType.ORCHESTRATOR_DECISION,
            col(DomainEvent.ticket_id).in_({a.ticket_id for a in candidates}),
            DomainEvent.created_at >= min(a.resolved_at or a.created_at for a in candidates),
        )
    ).all()
    signed: dict[tuple[str, str], list[datetime]] = defaultdict(list)
    for event in events:
        payload = _DecisionPayload.model_validate(json.loads(event.payload_json or "{}"))
        if payload.decision == OrchestratorDecision.APPROVED_DESIGN_PLAN.value and event.ticket_id:
            signed[(event.ticket_id, payload.stage_key)].append(as_utc(event.created_at))
    legacy: set[str] = set()
    for approval in candidates:
        resolved_at = as_utc(approval.resolved_at or approval.created_at)
        for at in signed.get((approval.ticket_id or "", approval.stage_key), []):
            if timedelta(0) <= at - resolved_at <= LEGACY_SIGN_OFF_WINDOW:
                legacy.add(approval.id)
                break
    return legacy


def _approval_interventions(
    session: Session, approvals: list[Approval]
) -> tuple[list[Intervention], int]:
    legacy = _legacy_design_sign_offs(session, approvals)
    found: list[Intervention] = []
    excluded = 0
    for approval in approvals:
        # A legacy design-plan sign-off left `resolved_by` empty, so the row
        # reads as a person's and is not one: the control plane settled it.
        attribution = (
            InterventionAttribution.CONTROL_PLANE
            if approval.id in legacy
            else attribute_approval(approval)
        )
        if attribution is not InterventionAttribution.PERSON:
            excluded += 1
            continue
        found.append(
            Intervention(
                ticket_id=approval.ticket_id,
                at=as_utc(approval.created_at),
                cause=classify_approval(approval),
                source=InterventionSource.APPROVAL,
                attribution=attribution,
                record_id=approval.id,
                detail=f"{approval.kind.value}: {approval.title}",
            )
        )
    return found, excluded


def _block_cause(
    payload: _BlockPayload, ticket: Ticket | None, still_open: bool
) -> InterventionCause | None:
    """The block's cause, or None for a kind that is never a person's (`TICKETS`)."""
    kind = payload.block_kind
    if kind is None and still_open and ticket is not None:
        kind = ticket.block_kind
    if kind is None:
        return InterventionCause.UNRECORDED_BLOCK
    return block_kind_cause(kind)


def _state_histories(
    session: Session, workspace_id: str | None, since: datetime
) -> dict[str, list[DomainEvent]]:
    """Every ticket's state changes since ``since``, oldest first."""
    query = select(DomainEvent).where(
        DomainEvent.type == EventType.TICKET_STATE_CHANGED,
        DomainEvent.created_at >= since,
        col(DomainEvent.ticket_id).is_not(None),
    )
    if workspace_id is not None:
        query = query.where(DomainEvent.workspace_id == workspace_id)
    by_ticket: dict[str, list[DomainEvent]] = defaultdict(list)
    for change in session.exec(query.order_by(col(DomainEvent.created_at))).all():
        if change.ticket_id:
            by_ticket[change.ticket_id].append(change)
    return by_ticket


@dataclass(frozen=True)
class _BlockEpisode:
    ticket_id: str
    change: DomainEvent
    payload: _BlockPayload
    entered: datetime
    #: When the next state change ended it; None while it is still blocked.
    ended: datetime | None


def _block_episodes(
    histories: dict[str, list[DomainEvent]], until: datetime
) -> Iterable[_BlockEpisode]:
    """Each non-rollup entry into `blocked` before ``until``, with when it ended."""
    for ticket_id, history in histories.items():
        for index, change in enumerate(history):
            entered = as_utc(change.created_at)
            if entered >= until:
                break
            payload = _BlockPayload.model_validate(json.loads(change.payload_json or "{}"))
            if payload.state is not TicketState.BLOCKED or payload.actor == _ROLLUP_ACTOR:
                continue
            following = history[index + 1] if index + 1 < len(history) else None
            ended = as_utc(following.created_at) if following else None
            yield _BlockEpisode(ticket_id, change, payload, entered, ended)


def _block_interventions(
    session: Session,
    workspace_id: str | None,
    since: datetime,
    until: datetime,
    approvals: list[Approval],
    tickets: dict[str, Ticket],
) -> tuple[list[Intervention], int]:
    cards: dict[str, list[datetime]] = defaultdict(list)
    for approval in approvals:
        if approval.ticket_id:
            cards[approval.ticket_id].append(as_utc(approval.created_at))

    found: list[Intervention] = []
    self_repaired = 0
    for episode in _block_episodes(_state_histories(session, workspace_id, since), until):
        if (episode.ended or utcnow()) - episode.entered < REPAIR_GRACE:
            self_repaired += 1
            continue
        if any(abs(at - episode.entered) <= CARD_PAIRING for at in cards[episode.ticket_id]):
            continue
        cause = _block_cause(
            episode.payload, tickets.get(episode.ticket_id), still_open=episode.ended is None
        )
        if cause is None:
            continue
        kind = episode.payload.block_kind
        found.append(
            Intervention(
                ticket_id=episode.ticket_id,
                at=episode.entered,
                cause=cause,
                source=InterventionSource.BLOCK,
                # However long it stood. `REPAIR_GRACE`'s comment has the
                # measurement that falsified the alternative.
                attribution=InterventionAttribution.UNATTRIBUTABLE,
                record_id=episode.change.id,
                detail=f"blocked ({kind.value if kind else 'kind unrecorded'})",
            )
        )
    return found, self_repaired


def _counts(interventions: Iterable[Intervention]) -> list[CauseCount]:
    tally = Counter(i.cause for i in interventions)
    return [CauseCount(cause=cause, count=n) for cause, n in tally.most_common()]


def _resolve_workspace(session: Session, slug: str) -> Workspace | None:
    if not slug:
        return None
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if workspace is None:
        raise ValueError(f"No workspace {slug!r}")
    return workspace


@dataclass(frozen=True)
class InterventionWindow:
    """Every intervention counted over one window, with what the report derives from them."""

    since: datetime
    until: datetime
    interventions: list[Intervention]
    finished: list[Ticket]
    #: Every ticket an approval or a state change in the window names, by id.
    tickets: dict[str, Ticket]
    automatic_excluded: int
    blocks_self_repaired: int


def interventions_in_window(
    session: Session, *, workspace_slug: str = "", days: int = 30
) -> InterventionWindow:
    """The interventions of the last ``days``, for one workspace or all, as the report counts them."""
    if days < 1:
        raise ValueError("days must be at least 1")
    workspace = _resolve_workspace(session, workspace_slug)
    workspace_id = workspace.id if workspace else None
    until = utcnow()
    since = until - timedelta(days=days)

    approval_query = select(Approval).where(
        Approval.created_at >= since, Approval.created_at < until
    )
    finished_query = select(Ticket).where(
        Ticket.state == TicketState.DONE,
        col(Ticket.resolved_at).is_not(None),
        col(Ticket.resolved_at) >= since,
        col(Ticket.resolved_at) < until,
    )
    if workspace_id is not None:
        approval_query = approval_query.where(Approval.workspace_id == workspace_id)
        finished_query = finished_query.where(Ticket.workspace_id == workspace_id)
    approvals = list(session.exec(approval_query).all())
    finished = list(session.exec(finished_query).all())

    from_approvals, automatic = _approval_interventions(session, approvals)
    ticket_ids = {a.ticket_id for a in approvals if a.ticket_id}
    block_query = select(DomainEvent.ticket_id).where(
        DomainEvent.type == EventType.TICKET_STATE_CHANGED, DomainEvent.created_at >= since
    )
    ticket_ids |= {tid for tid in session.exec(block_query).all() if tid}
    tickets = {
        t.id: t for t in session.exec(select(Ticket).where(col(Ticket.id).in_(ticket_ids))).all()
    }
    from_blocks, self_repaired = _block_interventions(
        session, workspace_id, since, until, approvals, tickets
    )
    return InterventionWindow(
        since=since,
        until=until,
        interventions=from_approvals + from_blocks,
        finished=finished,
        tickets=tickets,
        automatic_excluded=automatic,
        blocks_self_repaired=self_repaired,
    )


#: Why each source that cannot attribute its rows cannot, in the report's own
#: words. A source excluded with no stated reason reads as an oversight.
_CANNOT_ATTRIBUTE: dict[InterventionSource, str] = {
    InterventionSource.BLOCK: (
        "a block state-change event names the writing process in `actor`, not whoever ended "
        "the block: across all 595 non-rollup block episodes that ended, not one ending event "
        "names a person, so these rows cannot tell a person's action from one the harness "
        "performed or injected on their behalf"
    ),
}


def _refuse_unattributable_source(source: InterventionSource) -> None:
    """A count restricted to a source that cannot attribute its rows is refused.

    Not returned with a caveat somewhere else: the headline count carried
    exactly that caveat for a month and still read a third high, which is the
    half of this criterion the first half already proved does not work. The
    message names the source and why, because a caller handed a bare refusal
    asks the same question a different way.
    """
    reason = _CANNOT_ATTRIBUTE.get(source)
    if reason is None:
        return
    raise ValueError(
        f"An intervention count cannot be restricted to source {source.value!r}: {reason}. "
        "Read `unattributable` on the unrestricted report for that source's own number."
    )


def _unattributable_rows(interventions: Iterable[Intervention]) -> list[UnattributableRow]:
    """The non-person rows by source, each naming why its source cannot attribute.

    Counted and reported, never dropped. `CONTROL_PLANE` rows are not here:
    those never enter the window at all and are `automatic_excluded`, which is
    a different fact — the record answered, and the answer was not a person.
    """
    tally = Counter(
        i.source for i in interventions if i.attribution is InterventionAttribution.UNATTRIBUTABLE
    )
    return [
        UnattributableRow(source=source, count=count, reason=_CANNOT_ATTRIBUTE.get(source, ""))
        for source, count in sorted(tally.items(), key=lambda item: item[0].value)
    ]


def intervention_report(
    session: Session,
    *,
    workspace_slug: str = "",
    days: int = 30,
    top: int = 10,
    source: InterventionSource | None = None,
) -> InterventionReport:
    """Interventions per finished ticket over the last ``days``, for one workspace or all.

    The headline count, and every number derived from it, is the
    APPROVAL-SOURCED PERSON count. `source` narrows it further to one record
    type, and naming a type whose records cannot tell a person from the harness
    is refused rather than answered.

    `by_cause`, `daily`, `top_tickets` and `unclassified` are all computed from
    the same `counted` rows as `interventions`. Narrowing the headline and not
    the breakdown would leave a tally and the headline it sits under disagreeing
    one line apart on the same page — two answers to one number, which is the
    shape this repository keeps naming as the defect.
    """
    if source is not None:
        _refuse_unattributable_source(source)
    window = interventions_in_window(session, workspace_slug=workspace_slug, days=days)
    finished, tickets = window.finished, window.tickets
    counted = [
        i
        for i in window.interventions
        if i.attribution is InterventionAttribution.PERSON
        and (source is None or i.source is source)
    ]
    interventions = counted
    return InterventionReport(
        workspace_slug=workspace_slug,
        days=days,
        since=window.since,
        until=window.until,
        finished_tickets=len(finished),
        interventions=len(interventions),
        per_finished_ticket=round(len(interventions) / len(finished), 2) if finished else None,
        by_cause=_counts(interventions),
        automatic_excluded=window.automatic_excluded,
        blocks_self_repaired=window.blocks_self_repaired,
        unattributable=_unattributable_rows(window.interventions),
        daily=_daily(interventions, finished),
        top_tickets=_top_tickets(interventions, tickets, top),
        unclassified=[
            UnclassifiedRow(
                record_id=i.record_id,
                source=i.source,
                ticket_external_id=_external_id(tickets, i.ticket_id),
                detail=i.detail,
            )
            for i in interventions
            if i.cause is InterventionCause.UNCLASSIFIED
        ],
    )


def _external_id(tickets: dict[str, Ticket], ticket_id: str | None) -> str:
    ticket = tickets.get(ticket_id) if ticket_id else None
    return ticket.external_id if ticket else ""


def _daily(interventions: list[Intervention], finished: list[Ticket]) -> list[DayRow]:
    per_day: dict[date, list[Intervention]] = defaultdict(list)
    for intervention in interventions:
        per_day[intervention.at.date()].append(intervention)
    done_per_day = Counter(as_utc(t.resolved_at).date() for t in finished if t.resolved_at)
    return [
        DayRow(
            day=day,
            finished=done_per_day.get(day, 0),
            interventions=len(per_day.get(day, [])),
            by_cause=_counts(per_day.get(day, [])),
        )
        for day in sorted(set(per_day) | set(done_per_day))
    ]


def _top_tickets(
    interventions: list[Intervention], tickets: dict[str, Ticket], top: int
) -> list[TicketRow]:
    per_ticket: dict[str, list[Intervention]] = defaultdict(list)
    for intervention in interventions:
        if intervention.ticket_id:
            per_ticket[intervention.ticket_id].append(intervention)
    ranked = sorted(per_ticket.items(), key=lambda item: len(item[1]), reverse=True)[:top]
    return [
        TicketRow(
            external_id=_external_id(tickets, ticket_id),
            title=tickets[ticket_id].title if ticket_id in tickets else "",
            interventions=len(rows),
            by_cause=_counts(rows),
        )
        for ticket_id, rows in ranked
    ]
