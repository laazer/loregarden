"""What is happening in each initiative right now: its autopilot, and the agents on it.

The initiatives table asks "which of these is moving, and on what?". Walking
each initiative's subtree down to find its runs would load every ticket of a
257-piece initiative to find the two that run. Live work is the small set, so
this walks the other way: start from the running orchestrations, climb each
one's parent chain, and credit every initiative the chain reaches — as the
parent at the top, or as a member somewhere along it (`initiative_coverage`).

A fixed number of queries for the whole page, whatever the number of
initiatives: one for the runs, one per tree level climbed (at most the
hierarchy's depth), one for memberships along the chains, one for the plans.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from loregarden.models.domain import (
    AutopilotTicketRef,
    InitiativeMember,
    InitiativePlan,
    OrchestrationRun,
    OrchestrationRunStatus,
    Ticket,
    WorkItemType,
    comparable_utc,
)
from sqlmodel import Session, col, select


@dataclass
class InitiativeActivity:
    autopilot: bool = False
    #: Running orchestrations anywhere in the initiative's coverage.
    agents_running: int = 0
    #: The tickets those runs work, longest-running first, each once.
    active_tickets: list[AutopilotTicketRef] = field(default_factory=list)


def _running(session: Session) -> list[tuple[OrchestrationRun, Ticket]]:
    """Every running orchestration with its ticket, longest-running first."""
    rows = session.exec(
        select(OrchestrationRun, Ticket)
        .join(Ticket, col(Ticket.id) == col(OrchestrationRun.ticket_id))
        .where(OrchestrationRun.status == OrchestrationRunStatus.RUNNING)
    ).all()
    return sorted(
        rows,
        key=lambda row: (comparable_utc(row[0].started_at or row[0].created_at), row[0].id),
    )


def _chains(session: Session, tickets: list[Ticket]) -> dict[str, list[Ticket]]:
    """Ticket id -> the ticket and every ancestor above it, nearest first.

    One query per level for the whole batch; a parent loop or a dangling
    parent ends the chain where it breaks.
    """
    loaded: dict[str, Ticket] = {t.id: t for t in tickets}
    chains: dict[str, list[Ticket]] = {t.id: [t] for t in tickets}
    climbing = {t.id for t in tickets if t.parent_ticket_id}
    while climbing:
        wanted = {
            parent_id
            for ticket_id in climbing
            if (parent_id := chains[ticket_id][-1].parent_ticket_id) and parent_id not in loaded
        }
        if wanted:
            for row in session.exec(select(Ticket).where(col(Ticket.id).in_(wanted))).all():
                loaded[row.id] = row
        following: set[str] = set()
        for ticket_id in climbing:
            chain = chains[ticket_id]
            parent = loaded.get(chain[-1].parent_ticket_id or "")
            if parent is None or any(t.id == parent.id for t in chain):
                continue
            chain.append(parent)
            if parent.parent_ticket_id:
                following.add(ticket_id)
        climbing = following
    return chains


def _initiatives_over(
    chains: dict[str, list[Ticket]], memberships: dict[str, set[str]]
) -> dict[str, set[str]]:
    """Ticket id -> every initiative whose coverage holds it."""
    reached: dict[str, set[str]] = {}
    for ticket_id, chain in chains.items():
        found: set[str] = set()
        for ticket in chain:
            if ticket.work_item_type == WorkItemType.INITIATIVE:
                found.add(ticket.id)
            found |= memberships.get(ticket.id, set())
        reached[ticket_id] = found
    return reached


def _memberships(session: Session, ticket_ids: set[str]) -> dict[str, set[str]]:
    """Ticket id -> the initiatives that track it as a member."""
    if not ticket_ids:
        return {}
    by_ticket: dict[str, set[str]] = defaultdict(set)
    for row in session.exec(
        select(InitiativeMember).where(col(InitiativeMember.ticket_id).in_(ticket_ids))
    ).all():
        by_ticket[row.ticket_id].add(row.initiative_id)
    return by_ticket


def initiatives_covering(session: Session, ticket: Ticket) -> set[str]:
    """Every initiative whose coverage holds ``ticket``: as an ancestor, or as a member."""
    chains = _chains(session, [ticket])
    memberships = _memberships(session, {t.id for t in chains[ticket.id]})
    return _initiatives_over(chains, memberships)[ticket.id]


def _autopilots(session: Session, initiative_ids: list[str]) -> set[str]:
    """Which of ``initiative_ids`` have their own plan's autopilot on."""
    if not initiative_ids:
        return set()
    return set(
        session.exec(
            select(InitiativePlan.initiative_id).where(
                col(InitiativePlan.initiative_id).in_(initiative_ids),
                col(InitiativePlan.autopilot).is_(True),
            )
        ).all()
    )


def initiative_activity(
    session: Session, initiative_ids: list[str]
) -> dict[str, InitiativeActivity]:
    """Each initiative's autopilot switch and live runs; every id gets an entry."""
    activity = {initiative_id: InitiativeActivity() for initiative_id in initiative_ids}
    for initiative_id in _autopilots(session, initiative_ids):
        activity[initiative_id].autopilot = True

    running = _running(session)
    if not running:
        return activity
    chains = _chains(session, list({ticket.id: ticket for _run, ticket in running}.values()))
    ancestors = {t.id for chain in chains.values() for t in chain}
    reached = _initiatives_over(chains, _memberships(session, ancestors))
    for _run, ticket in running:
        for initiative_id in reached[ticket.id]:
            entry = activity.get(initiative_id)
            if entry is None:
                continue  # an initiative this page did not ask about
            entry.agents_running += 1
            if all(ref.id != ticket.id for ref in entry.active_tickets):
                entry.active_tickets.append(
                    AutopilotTicketRef(
                        id=ticket.id, external_id=ticket.external_id, title=ticket.title
                    )
                )
    return activity
