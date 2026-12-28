"""Every ticket's `criterion_ids_json` matches its criteria, whichever writer stored them.

Registered on every session's flush, as `closed_workflow_guard` is: dozens of
modules write `acceptance_criteria_json`, and one that forgot the ids would
break the key every settlement is found by. Before the flush writes anything,
the guard reads what each changed ticket has stored now, straight from the row
(a writer may have assigned over an expired attribute, so the ORM's history
need not hold the old value), and gives each criterion its id
(`services.criterion_ids.assign_ids`).

Then a settlement inserted without its criterion's id gets the id of the
criterion it names. `before_flush`, not a mapper `before_insert`: the models
declare no relationship, so nothing orders a ticket's UPDATE ahead of a
settlement's INSERT in the same flush, and the settlement would read the
criteria as they were.

A row that predates the ids, or whose ids drifted, is repaired the first time
anything flushes it; the migration that added the column backfilled the rest.
"""

from __future__ import annotations

import json
from typing import Any

from loregarden.models.domain import CriterionSettlement, Ticket
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_ids import assign_ids, load_ids, take_carried_ids
from sqlalchemy import event, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.orm.util import identity_key


def _stored(session: Session, ticket_id: str) -> tuple[list[str], list[str]]:
    row = (
        session.connection()
        .execute(
            text("SELECT acceptance_criteria_json, criterion_ids_json FROM tickets WHERE id = :id"),
            {"id": ticket_id},
        )
        .fetchone()
    )
    if row is None:
        return [], []
    return load_criteria(row[0]), load_ids(row[1])


def _needs_ids(ticket: Ticket, carried: list[str | None]) -> bool:
    state = inspect(ticket)
    if state.pending or carried:
        return True
    attrs = state.attrs
    if attrs.acceptance_criteria_json.history.has_changes():
        return True
    if attrs.criterion_ids_json.history.has_changes():
        return True
    return len(load_ids(ticket.criterion_ids_json)) != len(
        load_criteria(ticket.acceptance_criteria_json)
    )


def give_ticket_ids(session: Session, ticket: Ticket) -> None:
    """Write ``ticket``'s criterion ids from its criteria and what it stored before."""
    carried = take_carried_ids(ticket)
    if not _needs_ids(ticket, carried):
        return
    before_texts, before_ids = ([], []) if inspect(ticket).pending else _stored(session, ticket.id)
    texts = load_criteria(ticket.acceptance_criteria_json)
    ids = assign_ids(texts, before_texts=before_texts, before_ids=before_ids, carried=carried)
    if ids != load_ids(ticket.criterion_ids_json):
        ticket.criterion_ids_json = json.dumps(ids)


def _ticket_ids(session: Session, ticket_id: str, flushing: dict[str, Ticket]) -> dict[str, str]:
    """Criterion text to id, from the ticket in this flush or session, else its row."""
    in_session = flushing.get(ticket_id) or session.identity_map.get(
        identity_key(Ticket, ticket_id)
    )
    if in_session is not None:
        texts = load_criteria(in_session.acceptance_criteria_json)
        ids = load_ids(in_session.criterion_ids_json)
    else:
        texts, ids = _stored(session, ticket_id)
    return dict(zip(texts, ids, strict=True)) if len(texts) == len(ids) else {}


@event.listens_for(Session, "before_flush")
def ids_before_flush(session: Session, _context: Any, _instances: Any) -> None:
    touched = [*session.new, *session.dirty]
    # isinstance: SQLAlchemy session sets hold every mapped class
    tickets = [o for o in touched if isinstance(o, Ticket)]  # py-org: allow-isinstance
    for ticket in tickets:
        give_ticket_ids(session, ticket)
    flushing = {ticket.id: ticket for ticket in tickets}
    # isinstance: SQLAlchemy session sets hold every mapped class
    settlements = [
        o
        for o in session.new
        if isinstance(o, CriterionSettlement)  # py-org: allow-isinstance
        and not o.criterion_id
    ]
    for settlement in settlements:
        settlement.criterion_id = _ticket_ids(session, settlement.ticket_id, flushing).get(
            settlement.criterion
        )
