"""Findings a run filed: which of them are a parent's work, and recording a decision.

See `models.domain.discovery_tables`. This module answers "is this ticket part
of its parent's work?" for every reader that walks a parent's children (the
child pass, the rollup, the terminal sweep, the integration review, the
external harness, the autopilot), so they all answer it the same way:

- `owned_children`: a parent's children, minus every finding that is not a
  follow-up.
- `refuse_undecided`: the guard at `start_orchestration_run`, the one writer
  every dispatcher shares. A finding is not work until it is decided.
- `undecided_findings_of`: what a ticket's spec owner still has to decide.

The decision itself, and the round that asks for it, are `scope_round`'s.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from loregarden.models.domain import AgentRun, FindingDecision, Ticket, TicketDiscovery
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.finding_intake import Intake
from loregarden.services.finding_split import decide_split
from sqlalchemy import or_
from sqlmodel import Session, col, select


class UndecidedFinding(ValueError):
    """A dispatcher tried to start a finding whose scope nobody has decided.

    A `ValueError`, so every start path that already turns a refusal into a
    400 or an abandoned claim does the same with this one.
    """

    def __init__(self, ticket: Ticket, discovery: TicketDiscovery) -> None:
        super().__init__(
            f"{ticket.external_id} is a finding a run filed, and its scope has not been "
            "decided. Its source ticket's spec stage decides it (loregarden_decide_finding); "
            "it cannot be started before then."
        )
        self.discovery = discovery


def held_out_ids():
    """A subquery of findings that are not their parent's work: all but follow-ups.

    Undecided and deferred ones are not work here yet. Amended and dropped ones
    never were: an amendment became a criterion of its source, and a drop is
    not work at all. Counting their closed tickets as children would roll a
    source the finding was filed *under* up to ``done`` on the spot.
    """
    return select(TicketDiscovery.filed_ticket_id).where(
        or_(
            col(TicketDiscovery.decision).is_(None),
            TicketDiscovery.decision != FindingDecision.FOLLOW_UP,
        )
    )


#: Batched ``IN (...)`` reads chunk here. SQLite's bound-parameter limit is 999 and
#: `workflow_service._ID_CHUNK` sets the precedent for staying well inside it; this
#: sits lower still so a chunk of ids *plus* `held_out_ids`' own bound value fits
#: inside the 400 one statement is budgeted (lg-carry-product-3348).
ID_CHUNK = 300


def in_chunks(ids: Sequence[str]) -> Iterator[list[str]]:
    """``ids``, deduplicated and emptied of blanks, in :data:`ID_CHUNK` batches.

    Yields nothing for no ids, so a caller cannot emit the ``IN ()`` no index serves.
    """
    unique = [value for value in dict.fromkeys(ids) if value]
    for start in range(0, len(unique), ID_CHUNK):
        yield unique[start : start + ID_CHUNK]


def owned_children_of(parent_ids: Sequence[str]):
    """The one where-clause: children of these parents, minus held-out findings.

    :func:`owned_children` and :func:`owned_children_by_parent` both read it from
    here rather than restating it, so "whose children are the parent's work" has
    one definition and a grouped read cannot drift into waiting on an undecided
    finding (lg-carry-product-3348).
    """
    return select(Ticket).where(
        col(Ticket.parent_ticket_id).in_(list(parent_ids)),
        col(Ticket.id).not_in(held_out_ids()),
    )


def owned_children(parent_id: str):
    """A ``select(Ticket)`` of the children that are the parent's work."""
    return owned_children_of([parent_id])


def owned_children_by_parent(
    session: Session, parent_ids: Sequence[str]
) -> dict[str, list[Ticket]]:
    """:func:`owned_children` for many parents at once, grouped by parent id.

    One chunked read instead of one read per parent: the Ticket Studio commit's
    review pass asked this of 121 candidates one at a time. Every id in
    ``parent_ids`` gets an entry, so a parent with no owned children is an empty
    list rather than a miss the caller re-queries.
    """
    grouped: dict[str, list[Ticket]] = {parent_id: [] for parent_id in parent_ids}
    for chunk in in_chunks(parent_ids):
        for child in session.exec(owned_children_of(chunk)).all():
            if child.parent_ticket_id is not None:
                grouped.setdefault(child.parent_ticket_id, []).append(child)
    return grouped


def has_owned_children(session: Session, parent_id: str) -> bool:
    return session.exec(owned_children(parent_id).limit(1)).first() is not None


def undecided(session: Session, ticket_id: str) -> TicketDiscovery | None:
    """The ticket's finding row while its scope is undecided; None otherwise."""
    return session.exec(
        select(TicketDiscovery).where(
            TicketDiscovery.filed_ticket_id == ticket_id,
            col(TicketDiscovery.decision).is_(None),
        )
    ).first()


def undecided_findings_of(session: Session, source: Ticket) -> list[tuple[TicketDiscovery, Ticket]]:
    """Open findings filed against ``source`` that still wait for its scope decision."""
    rows = session.exec(
        select(TicketDiscovery, Ticket)
        .join(Ticket, col(Ticket.id) == TicketDiscovery.filed_ticket_id)
        .where(TicketDiscovery.source_ticket_id == source.id)
        .where(col(TicketDiscovery.decision).is_(None))
        .where(col(Ticket.state).not_in(CLOSED_TICKET_STATES))
        .order_by(col(TicketDiscovery.filed_at))
    ).all()
    return [(row, ticket) for row, ticket in rows]


def refuse_undecided(session: Session, ticket: Ticket) -> None:
    """Refuse to start an undecided finding. A terminal one starts nothing anyway."""
    if ticket.state in CLOSED_TICKET_STATES:
        return
    discovery = undecided(session, ticket.id)
    if discovery is not None:
        raise UndecidedFinding(ticket, discovery)


def record_discovery(
    session: Session, run: AgentRun, filed: Ticket, *, intake: Intake | None = None
) -> TicketDiscovery:
    """Record that ``run`` filed ``filed`` while working on its own ticket. Undecided.

    ``intake`` is what the filing check found (`finding_intake`): the files of
    the source ticket's own work it names, and the open tickets it was said to
    differ from.
    """
    row = TicketDiscovery(
        filed_ticket_id=filed.id,
        source_ticket_id=run.ticket_id,
        agent_run_id=run.id,
        orchestration_run_id=run.orchestration_run_id,
    )
    if intake is not None:
        row.own_work_paths_json = json.dumps(intake.own_work_paths)
        row.distinct_from_json = json.dumps(intake.distinct_from)
        row.distinct_reason = intake.distinct_reason
        row.observed = intake.observed
        row.observation = intake.observation
        if intake.split_scope:
            source = session.get(Ticket, run.ticket_id)
            decide_split(row, run, intake.split_scope, source.external_id if source else "")
    session.add(row)
    return row
