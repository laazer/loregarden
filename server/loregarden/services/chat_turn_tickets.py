"""Which tickets a chat turn declares its work belongs to, and the trailer it earns.

`delivered_by_trailer` settles a done ticket from ``Ticket: <external id>`` on a
line of its own in a commit the base holds. A Home chat turn published no such
line: `subject_for_chat_session` names the conversation and the run, so no fix a
chat turn lands could ever settle itself, and every one cost two hand calls
(lg-carry-product-3396).

The signal is **declared, never inferred.** Nothing in a chat run's state says
which ticket its diff belongs to — `domain_events` held no row for a chat run at
all, read live 2026-12-16 — and a rail that guessed from the branch name, the
thread title or the diff would name the wrong ticket on the turns that touch
two. So the turn says so, through `loregarden_declare_turn_ticket`, and this
module is the only reader of that declaration.

One event per (run, ticket): a turn that declares the same ticket twice has said
one thing twice, and a second row would put the trailer in the message twice.
"""

from __future__ import annotations

import logging

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import DomainEvent, Ticket
from loregarden.models.domain.enums import EventType
from pydantic import BaseModel, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def declare_turn_ticket(session: Session, run_id: str, ticket: Ticket) -> dict[str, object]:
    """Record that ``run_id``'s work belongs to ``ticket``; idempotent per pair.

    Returns what the declaration now says — every ticket the run has declared,
    in the order the publish will write them — so a caller sees the whole
    trailer rather than only its own line.
    """
    external_id = ticket.external_id or ticket.id
    already = external_id in declared_ticket_ids(session, run_id)
    if not already:
        event_bus.publish(
            session,
            EventType.CHAT_TURN_TICKET_DECLARED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            run_id=run_id,
            payload={"external_id": external_id},
        )
    return {
        "run_id": run_id,
        "ticket": external_id,
        "already_declared": already,
        "declared": declared_ticket_ids(session, run_id),
    }


def declared_ticket_ids(session: Session, run_id: str | None) -> list[str]:
    """External ids ``run_id`` declared, oldest declaration first, deduplicated.

    Declaration order, not alphabetical: the turn said them in the order it did
    the work, and a stable order is what makes the commit message reproducible.
    """
    if not run_id:
        return []
    rows = session.exec(
        select(DomainEvent)
        .where(
            col(DomainEvent.run_id) == run_id,
            col(DomainEvent.type) == EventType.CHAT_TURN_TICKET_DECLARED,
        )
        .order_by(col(DomainEvent.created_at), col(DomainEvent.id))
    ).all()
    seen: list[str] = []
    for row in rows:
        external_id = _external_id(row)
        if external_id and external_id not in seen:
            seen.append(external_id)
    return seen


class _Declaration(BaseModel):
    """What a declaration event's payload carries. Parsed, never duck-typed."""

    external_id: str = ""


def _external_id(row: DomainEvent) -> str:
    try:
        return _Declaration.model_validate_json(row.payload_json or "{}").external_id
    except ValidationError:
        logger.warning(
            "Chat turn ticket declaration %s has an unreadable payload; left out of the trailer",
            row.id,
        )
        return ""


def trailer_lines(declared: list[str]) -> list[str]:
    """``Ticket: <id>`` per declared ticket — the shape `delivered_by_trailer` reads."""
    return [f"Ticket: {external_id}" for external_id in declared]
