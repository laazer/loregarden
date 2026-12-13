"""Monotonic named unresolved set. Live derive stays honest in stage_verdict.

The only module that may persist, drop, or waive a named unresolved item.
persist never shrinks. clear (producer + live gone; for a missing-evidence
name, its stage + live gone) and waive (non-empty reason) are the only drops. Do not import gate_producer.

Durable names carry forward, never backward: a stage is not held by a name a
later stage raised (`_item_visible`'s `later_stages`). A missing-evidence name
is owed by a later stage (blob-sprite-studio-227). A handoff item raised later
is a complaint the later stage sent back to be answered, and only it may judge
the answer: lg-carry-product-2917's spec answered test-design's
`spec_gaps_reported` and was held on it twice while test-design, the one agent
that could clear it, never ran. Either name stays open and holds its own stage
again when the workflow reaches it.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import Artifact, Ticket
from loregarden.models.domain.enums import UnresolvedArtifactKind, utcnow
from loregarden.services.stages.stage_report import WaiverItem
from loregarden.services.stages.stage_verdict import UnresolvedItem
from loregarden.services.workflow_service import resolve_ticket_stages
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

HUMAN_AGENT_ID = "human"
EVIDENCE_PREFIX = "evidence:"
HANDOFF_PREFIX = "handoff:"


@dataclass(frozen=True)
class OpenShrinkFinding:
    """One ticket whose latest OPEN is missing a previously recorded name with no audit."""

    ticket_id: str
    entered_at: datetime | None
    detail: str


@dataclass(frozen=True)
class LedgerActor:
    """Who is asking the ledger to persist, clear, or waive.

    Bound from the calling AgentRun (or the literal ``human``), never from a
    document field the clearer writes.
    """

    agent_id: str
    stage_key: str = ""


class UnresolvedOpenItem(BaseModel):
    """One name in an OPEN snapshot."""

    model_config = ConfigDict(extra="ignore")

    name: str
    producer_agent_id: str = ""
    producer_stage_key: str = ""
    first_seen_run_id: str = ""
    stage_key: str = ""
    durable: bool = False


class UnresolvedOpenPayload(BaseModel):
    """Current named set after a write-path merge."""

    model_config = ConfigDict(extra="ignore")

    items: list[UnresolvedOpenItem] = Field(default_factory=list)


class UnresolvedWaiverPayload(BaseModel):
    """Audit row for one waived name."""

    model_config = ConfigDict(extra="ignore")

    name: str
    reason: str
    actor: LedgerActor
    run_id: str = ""
    when: datetime = Field(default_factory=utcnow)


class UnresolvedClearPayload(BaseModel):
    """Audit row for one producer-clear."""

    model_config = ConfigDict(extra="ignore")

    name: str
    actor: LedgerActor
    run_id: str = ""


def persist_unresolved(
    session: Session,
    ticket: Ticket,
    live: Sequence[UnresolvedItem],
    actor: LedgerActor,
    *,
    run_id: str = "",
) -> None:
    """Union new live names into OPEN. Never shrinks."""
    current = list(_current_open_items(session, ticket))
    by_name = {item.name: item for item in current}
    waived = _waived_names(session, ticket)
    added = False
    for item in live:
        if not item.name or item.name in by_name or item.name in waived:
            continue
        by_name[item.name] = _open_item_from_live(item, actor, run_id)
        added = True
    if not added and current:
        return
    if not by_name:
        return
    _write_open(session, ticket, list(by_name.values()))


def visible_unresolved(
    session: Session,
    ticket: Ticket,
    live: Sequence[UnresolvedItem],
    *,
    current_stage_key: str,
    actor: LedgerActor | None = None,
) -> tuple[UnresolvedItem, ...]:
    """Persisted ∪ live, filtered by durable/ephemeral. No writes."""
    by_name: dict[str, UnresolvedItem] = {}
    later = _stages_after(session, ticket, current_stage_key)
    waived = _waived_names(session, ticket)
    # How an item reads to the agent (`detail`, `is_claim`) is derived on every
    # pass rather than stored; only the name and its producer are. So a name the
    # persisted snapshot also holds takes those two back from the live item —
    # otherwise the stored row wins and the agent is sent back the bare name, or
    # its own claim reflected at it.
    live_by_name = {item.name: item for item in live}
    for item in _current_open_items(session, ticket):
        if _item_visible(
            item.name,
            item.producer_agent_id,
            item.stage_key or item.producer_stage_key,
            current_stage_key=current_stage_key,
            actor=actor,
            durable=item.durable or _is_durable(item.name),
            later_stages=later,
            live=item.name in live_by_name,
        ):
            fresh = live_by_name.get(item.name)
            by_name[item.name] = UnresolvedItem(
                name=item.name,
                producer_agent_id=item.producer_agent_id,
                producer_stage_key=_producing_stage(item),
                detail=fresh.detail if fresh else "",
                is_claim=fresh.is_claim if fresh else False,
            )
    for item in live:
        if not item.name or item.name in by_name or item.name in waived:
            continue
        if _item_visible(
            item.name,
            item.producer_agent_id,
            item.producer_stage_key,
            current_stage_key=current_stage_key,
            actor=actor,
            durable=_is_durable(item.name),
            later_stages=later,
            live=True,
        ):
            by_name[item.name] = item
    return tuple(by_name[name] for name in sorted(by_name))


def clear(
    session: Session,
    ticket: Ticket,
    name: str,
    actor: LedgerActor,
    live: Sequence[UnresolvedItem] = (),
) -> bool:
    """Drop ``name`` iff the actor may clear it and live no longer emits it."""
    if actor.agent_id == HUMAN_AGENT_ID:
        return False
    item = _open_item(session, ticket, name)
    if item is None:
        return False
    if not _may_clear(item, actor):
        return False
    if name in {entry.name for entry in live}:
        return False
    remaining = [entry for entry in _current_open_items(session, ticket) if entry.name != name]
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=UnresolvedArtifactKind.CLEAR,
            title=f"Unresolved clear — {name}",
            content_json=UnresolvedClearPayload(name=name, actor=actor).model_dump_json(),
        )
    )
    session.flush()
    _write_open(session, ticket, remaining)
    return True


def waive(
    session: Session,
    ticket: Ticket,
    name: str,
    reason: str,
    actor: LedgerActor,
    *,
    run_id: str = "",
) -> bool:
    """Drop ``name`` after a non-empty written reason. Writes WAIVER first."""
    stripped = reason.strip()
    if not stripped:
        return False
    item = _open_item(session, ticket, name)
    if item is None:
        return False
    if actor.agent_id != HUMAN_AGENT_ID and not _producer_matches(item, actor):
        return False
    remaining = [entry for entry in _current_open_items(session, ticket) if entry.name != name]
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=UnresolvedArtifactKind.WAIVER,
            title=f"Unresolved waiver — {name}",
            content_json=UnresolvedWaiverPayload(
                name=name,
                reason=stripped,
                actor=actor,
                run_id=run_id,
                when=utcnow(),
            ).model_dump_json(),
        )
    )
    session.flush()
    _write_open(session, ticket, remaining)
    return True


def settle_unresolved(
    session: Session,
    ticket: Ticket,
    live: Sequence[UnresolvedItem],
    actor: LedgerActor,
    waivers: Sequence[WaiverItem] = (),
    *,
    current_stage_key: str,
    stage_keys_in_order: Sequence[str],
    run_id: str = "",
) -> tuple[UnresolvedItem, ...]:
    """Persist new names; producer-waive; producer-clear live-gone; return the
    visible names that can hold this stage.

    ``stage_keys_in_order`` is the ticket's resolved stage keys in workflow
    order, and only scopes the *hold* — nothing is dropped from the ledger and
    nothing leaves the agent's prompt (``visible_unresolved``). It is required,
    with no default: a pin is a claim about every path that runs the pinned
    thing, and a caller that passed nothing did not get a weaker hold scope, it
    got none, silently. Every caller can name the order — a parallel review
    member resolves it from the ticket's own workflow the same way the stage
    lane already resolves its ``stage_def``.
    """
    persist_unresolved(session, ticket, live, actor, run_id=run_id)
    live_names = {item.name for item in live}
    for waiver in waivers:
        waive(session, ticket, waiver.name, waiver.reason, actor, run_id=run_id)
    for item in _current_open_items(session, ticket):
        if item.name not in live_names:
            clear(session, ticket, item.name, actor, live=live)
    visible = visible_unresolved(
        session, ticket, live, current_stage_key=current_stage_key, actor=actor
    )
    order = tuple(stage_keys_in_order)
    return tuple(item for item in visible if _can_hold(item, current_stage_key, order))


def _can_hold(item: UnresolvedItem, current_stage_key: str, order: tuple[str, ...]) -> bool:
    """Whether ``item`` may hold ``current_stage_key``'s claimed pass.

    A durable name is cleared only by the stage that raised it (``_may_clear``),
    and rework only ever routes upstream — ``workflow_routing`` discards a
    forward target outright. So a name raised at a *later* stage is unreachable
    from here: holding this stage's pass on it converts the pass to needs_rework
    and reroutes to this same stage, every round, until the loop cap blocks the
    ticket with a name no agent was ever able to clear. It stays open, stays in
    the prompt, and holds the pass of its own stage when the cursor reaches it
    again — which it must, to finish.

    An owner this stage can reach (itself, or an earlier stage a reject can be
    routed to) still holds, so nothing advances past a name someone can act on.
    """
    owner = item.producer_stage_key
    if not owner or owner == current_stage_key:
        return True
    if owner not in order or current_stage_key not in order:
        return True
    return order.index(owner) < order.index(current_stage_key)


def open_items(session: Session, ticket: Ticket) -> tuple[UnresolvedOpenItem, ...]:
    """Items on the newest OPEN snapshot, or empty when none / unreadable."""
    return _current_open_items(session, ticket)


def tickets_with_open_names(session: Session) -> list[str]:
    """Ids of tickets that have ever written an OPEN snapshot."""
    return list(
        session.exec(
            select(Artifact.ticket_id)
            .where(Artifact.kind == UnresolvedArtifactKind.OPEN)
            .distinct()
        ).all()
    )


def persisted_open_names(session: Session, ticket: Ticket) -> tuple[str, ...]:
    """Names on the newest OPEN snapshot, or empty when none / unreadable."""
    return tuple(item.name for item in _current_open_items(session, ticket))


def detect_unaudited_open_shrink(session: Session) -> list[OpenShrinkFinding]:
    """Names absent from latest OPEN that left an earlier snapshot with no audit."""
    found: list[OpenShrinkFinding] = []
    for ticket_id, rows in _open_rows_by_ticket(session).items():
        if len(rows) < 2:
            continue
        latest_row, latest = rows[-1]
        latest_names = {item.name for item in latest.items}
        missing: dict[str, UnresolvedOpenItem] = {}
        for older_row, older in rows[:-1]:
            for item in older.items:
                if item.name in latest_names or item.name in missing:
                    continue
                if _has_audit(session, ticket_id, item.name, after=older_row.created_at):
                    continue
                missing[item.name] = item
        if not missing:
            continue
        ticket = session.get(Ticket, ticket_id)
        label = ticket.external_id if ticket is not None else ticket_id
        found.append(
            OpenShrinkFinding(
                ticket_id=ticket_id,
                entered_at=latest_row.created_at,
                detail=(f"{label} OPEN dropped {', '.join(sorted(missing))} without CLEAR/WAIVER"),
            )
        )
    return found


def repair_unaudited_open_shrink(session: Session, ticket_ids: Sequence[str]) -> int:
    """Restore missing names onto a new OPEN snapshot. Does not invent audit rows."""
    repaired = 0
    wanted = {ticket_id for ticket_id in ticket_ids if ticket_id}
    for ticket_id in wanted:
        ticket = session.get(Ticket, ticket_id)
        if ticket is None:
            continue
        rows = _open_rows_by_ticket(session).get(ticket_id, [])
        if len(rows) < 2:
            continue
        _latest_row, latest = rows[-1]
        by_name = {item.name: item for item in latest.items}
        for older_row, older in rows[:-1]:
            for item in older.items:
                if item.name in by_name:
                    continue
                if _has_audit(session, ticket_id, item.name, after=older_row.created_at):
                    continue
                by_name[item.name] = item
        if set(by_name) == {item.name for item in latest.items}:
            continue
        _write_open(session, ticket, list(by_name.values()))
        repaired += 1
    return repaired


def _producing_stage(item: UnresolvedOpenItem) -> str:
    """The stage that raised ``item``, or "" when the row records none.

    ``producer_stage_key`` is the signal's own field. Rows written before a
    signal populated it carry the stage on ``stage_key``, set from the actor
    that first persisted the name, so reading both makes a stored row's owner
    readable rather than leaving the stage-keyed rules below true only of names
    raised later.
    """
    return item.producer_stage_key or item.stage_key


def _is_durable(name: str) -> bool:
    return is_handoff_name(name) or is_evidence_name(name)


def _open_item_from_live(
    item: UnresolvedItem, actor: LedgerActor, run_id: str
) -> UnresolvedOpenItem:
    return UnresolvedOpenItem(
        name=item.name,
        producer_agent_id=item.producer_agent_id,
        producer_stage_key=item.producer_stage_key,
        first_seen_run_id=run_id,
        stage_key=item.producer_stage_key or actor.stage_key,
        durable=_is_durable(item.name),
    )


def _item_visible(
    name: str,
    producer_agent_id: str,
    stage_key: str,
    *,
    current_stage_key: str,
    actor: LedgerActor | None,
    durable: bool,
    later_stages: frozenset[str],
    live: bool,
) -> bool:
    # A missing-evidence name is owed by the stage whose required_evidence names
    # it, and that stage re-derives it live at its own exit. Shown to a stage
    # ordered before it (a ticket sent back to test-design), it is a debt that
    # stage can neither pay nor clear, so it would hold that stage forever.
    if is_evidence_name(name) and stage_key in later_stages:
        return False
    # A handoff item a later stage raised is its request to this stage, and
    # only its producer may judge the answer (`_producer_matches`). Once the
    # latest handoff stops reporting it, holding this stage on it sends the
    # stage back to itself, and the producer never runs to clear it.
    if is_handoff_name(name) and stage_key in later_stages and not live:
        return False
    if durable or _is_durable(name):
        return True
    if stage_key != current_stage_key:
        return False
    if actor is not None and producer_agent_id != actor.agent_id:
        return False
    return True


def _stages_after(session: Session, ticket: Ticket, current_stage_key: str) -> frozenset[str]:
    """Keys of the stages ordered after ``current_stage_key`` in the ticket's workflow.

    Empty when the current stage is not in the workflow, so nothing is hidden on a guess.
    """
    _, stages = resolve_ticket_stages(session, ticket)
    current = next((stage for stage in stages if stage.key == current_stage_key), None)
    if current is None:
        return frozenset()
    return frozenset(stage.key for stage in stages if stage.order > current.order)


def is_evidence_name(name: str) -> bool:
    return name.startswith(EVIDENCE_PREFIX)


def is_handoff_name(name: str) -> bool:
    return name.startswith(HANDOFF_PREFIX)


def _may_clear(item: UnresolvedOpenItem, actor: LedgerActor) -> bool:
    """Whether ``actor`` may clear ``item`` once live no longer emits it.

    A durable name — a missing-evidence name or an incomplete handoff item —
    belongs to the stage whose check raised it, not to the agent that happened
    to run it: the live check is the same query whoever runs the stage. Binding
    it to the agent left it open forever once a different agent took the stage
    over (a repair turn raised it, the implementer attached the proof), so every
    pass was turned into needs_rework until the loop cap blocked the ticket.
    That fix reached ``evidence:`` names only; a ``handoff:`` name, whose
    producer is the document's ``from_agent``, kept the agent rule and kept the
    same trap, which is what this now closes.
    """
    owner = _producing_stage(item)
    if _is_durable(item.name) and owner:
        return actor.stage_key == owner
    return _producer_matches(item, actor)


def _producer_matches(item: UnresolvedOpenItem, actor: LedgerActor) -> bool:
    if item.producer_stage_key == "":
        return actor.agent_id == item.producer_agent_id
    return actor.agent_id == item.producer_agent_id and actor.stage_key == item.producer_stage_key


def _newest_open_row(session: Session, ticket: Ticket) -> Artifact | None:
    rows = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == UnresolvedArtifactKind.OPEN)
        .order_by(col(Artifact.created_at).desc())
    ).all()
    return rows[0] if rows else None


def _parse_open(row: Artifact, *, ticket_label: str) -> UnresolvedOpenPayload:
    try:
        return UnresolvedOpenPayload.model_validate_json(row.content_json)
    except ValidationError:
        logger.warning(
            "Ignoring malformed unresolved_open on ticket %s", ticket_label, exc_info=True
        )
        return UnresolvedOpenPayload()


def _current_open_items(session: Session, ticket: Ticket) -> tuple[UnresolvedOpenItem, ...]:
    row = _newest_open_row(session, ticket)
    if row is None:
        return ()
    return tuple(_parse_open(row, ticket_label=ticket.external_id).items)


def _open_item(session: Session, ticket: Ticket, name: str) -> UnresolvedOpenItem | None:
    return next((item for item in _current_open_items(session, ticket) if item.name == name), None)


def _write_open(session: Session, ticket: Ticket, items: Sequence[UnresolvedOpenItem]) -> None:
    previous = _current_open_items(session, ticket)
    prev_names = {item.name for item in previous}
    new_names = {item.name for item in items}
    dropped = prev_names - new_names
    if dropped:
        previous_row = _newest_open_row(session, ticket)
        after = previous_row.created_at if previous_row is not None else None
        unaudited = {
            name for name in dropped if not _has_audit(session, ticket.id, name, after=after)
        }
        if unaudited:
            raise ValueError(f"OPEN snapshot shrinks {sorted(unaudited)} without CLEAR/WAIVER")
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=UnresolvedArtifactKind.OPEN,
            title="Unresolved open",
            content_json=UnresolvedOpenPayload(items=list(items)).model_dump_json(),
        )
    )
    session.commit()


def _has_audit(session: Session, ticket_id: str, name: str, *, after: datetime | None) -> bool:
    kinds = (UnresolvedArtifactKind.CLEAR, UnresolvedArtifactKind.WAIVER)
    rows = session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket_id, col(Artifact.kind).in_(kinds))
    ).all()
    for row in rows:
        if after is not None and row.created_at is not None and row.created_at < after:
            continue
        parsed_name = _audit_name(row)
        if parsed_name == name:
            return True
    return False


def _waived_names(session: Session, ticket: Ticket) -> set[str]:
    rows = session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id, Artifact.kind == UnresolvedArtifactKind.WAIVER
        )
    ).all()
    names: set[str] = set()
    for row in rows:
        name = _audit_name(row)
        if name:
            names.add(name)
    return names


def _audit_name(row: Artifact) -> str:
    try:
        if row.kind == UnresolvedArtifactKind.WAIVER:
            return UnresolvedWaiverPayload.model_validate_json(row.content_json).name
        if row.kind == UnresolvedArtifactKind.CLEAR:
            return UnresolvedClearPayload.model_validate_json(row.content_json).name
    except ValidationError:
        logger.warning("Ignoring malformed %s artifact %s", row.kind, row.id, exc_info=True)
    return ""


def _open_rows_by_ticket(
    session: Session,
) -> dict[str, list[tuple[Artifact, UnresolvedOpenPayload]]]:
    rows = session.exec(
        select(Artifact)
        .where(Artifact.kind == UnresolvedArtifactKind.OPEN)
        .order_by(col(Artifact.created_at).asc())
    ).all()
    grouped: dict[str, list[tuple[Artifact, UnresolvedOpenPayload]]] = {}
    for row in rows:
        grouped.setdefault(row.ticket_id, []).append(
            (row, _parse_open(row, ticket_label=row.ticket_id))
        )
    return grouped
