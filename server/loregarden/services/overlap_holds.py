"""Which overlaps are worth making a ticket wait for, and dropping the waits that are not.

`path_claims.sibling_overlaps` reports every overlap, so an agent and the ticket
page can be warned about it. Warning is cheap; waiting is not. Two kinds of
overlap are reported and never waited for:

- **A folder.** "I will add tests in `backend/tests/`" meets every sibling with
  a test there, and says nothing about which file either will write. Only a file
  both tickets name is a predicted conflict. blob-sprite-studio-218's plan named
  two tests folders and waited for blob-sprite-studio-204 over test files 218 had
  no reason to open.
- **A sibling that has stopped.** A blocked or parked ticket is not in flight:
  someone has to act before it writes again, so waiting for it has no end.
  218 waited for blob-sprite-studio-227, blocked on evidence its sandbox cannot
  produce. If the sibling resumes before this ticket has written, the next
  dispatch check orders the two again; if it resumes later, whichever lands
  second may have a conflict to resolve. That is the price of not waiting.

`sibling_overlap_order` asks `overlap_to_wait_for` before it links a wait. A
wait linked before its sibling stopped, or on an older plan, is dropped by
`OVERLAP_WAITS_STAND_ON_A_SHARED_FILE`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date

from loregarden.models.domain import (
    InvariantReentry,
    OrchestratorDecision,
    Ticket,
    TicketDependency,
    TicketState,
)
from loregarden.models.domain.path_claim_enums import ClaimOutcome
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.path_claims import ClaimsRead, SiblingOverlap, ticket_claims
from loregarden.services.sibling_order_edges import ORDER_CREATED_BY
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from sqlmodel import Session, col, select

#: Stopped until someone acts, so nothing is about to be written.
STOPPED_STATES = frozenset({TicketState.BLOCKED, TicketState.PARKED})


def shared_files(ours: Iterable[str], theirs: Iterable[str]) -> set[str]:
    """The files both name. A folder (trailing ``/``) names none of the files in it."""
    return {path for path in set(ours) & set(theirs) if not path.endswith("/")}


def overlap_to_wait_for(ours: Iterable[str], overlap: SiblingOverlap) -> SiblingOverlap | None:
    """``overlap`` cut to the files both tickets name, or None when it is not worth a wait."""
    if overlap.sibling.state in STOPPED_STATES:
        return None
    files = shared_files(ours, (claim.path for claim in overlap.shared))
    if not files:
        return None
    return SiblingOverlap(
        sibling=overlap.sibling,
        shared=tuple(claim for claim in overlap.shared if claim.path in files),
    )


class _Claims:
    """Each ticket's claims, read once per pass: siblings share most of their waits."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._read: dict[str, ClaimsRead] = {}

    def of(self, ticket: Ticket) -> ClaimsRead:
        if ticket.id not in self._read:
            self._read[ticket.id] = ticket_claims(self._session, ticket)
        return self._read[ticket.id]


def _why_not_worth_waiting(claims: _Claims, ticket: Ticket, sibling: Ticket) -> str | None:
    """Why this wait should go, or None to keep it.

    Kept when the sibling is done or has landed: the hold clears it when the
    work reaches this ticket's base, and dropping it early would start this one
    without that work. Kept too when either side's claims were not all read,
    since a file nobody could read may be the one they share.
    """
    if sibling.state in CLOSED_TICKET_STATES or sibling.landed_sha:
        return None
    if sibling.state in STOPPED_STATES:
        return f"{sibling.external_id} ({sibling.state.value})"
    ours, theirs = claims.of(ticket), claims.of(sibling)
    if ours.drops or theirs.drops or ClaimOutcome.UNAVAILABLE in (ours.outcome, theirs.outcome):
        return None
    if shared_files(ours.claims, theirs.claims):
        return None
    return f"{sibling.external_id} (they name no file in common)"


def _waits_to_drop(session: Session) -> dict[str, list[tuple[TicketDependency, str]]]:
    """Each open ticket's overlap waits that should go, with why, by ticket id."""
    claims = _Claims(session)
    found: dict[str, list[tuple[TicketDependency, str]]] = defaultdict(list)
    rows = session.exec(
        select(TicketDependency, Ticket)
        .join(Ticket, col(Ticket.id) == col(TicketDependency.ticket_id))
        .where(
            TicketDependency.created_by == ORDER_CREATED_BY,
            col(Ticket.state).not_in(CLOSED_TICKET_STATES),
        )
    ).all()
    for edge, ticket in rows:
        sibling = session.get(Ticket, edge.depends_on_ticket_id)
        why = _why_not_worth_waiting(claims, ticket, sibling) if sibling else None
        if why is not None:
            found[ticket.id].append((edge, why))
    return found


def _sentence(ticket: Ticket, reasons: Mapping[str, str]) -> str:
    return f"{ticket.external_id} no longer waits for {', '.join(sorted(reasons.values()))}."


def tickets_with_waits_to_drop(session: Session) -> list[Violation]:
    """Open tickets waiting on an overlap `overlap_to_wait_for` would not link today."""
    return [
        Violation(
            subject_id=ticket_id,
            ticket_id=ticket_id,
            entered_at=max(edge.created_at for edge, _why in waits),
            detail=(
                f"waits on siblings it should not: {', '.join(sorted(why for _edge, why in waits))}"
            ),
        )
        for ticket_id, waits in _waits_to_drop(session).items()
    ]


def drop_waits(session: Session, violations: Sequence[Violation]) -> int:
    """Remove those waits, saying why on each ticket's history; reads them afresh.

    A wait a person linked is not `ORDER_CREATED_BY` and stays. `HELD_TICKETS_RESUME`
    then resumes a ticket nothing else holds.
    """
    dependencies = TicketDependencyService(session)
    current = _waits_to_drop(session)
    repaired = 0
    for violation in violations:
        ticket = session.get(Ticket, violation.subject_id)
        if ticket is None:
            continue
        # Both ids before the first removal: it commits, and the row is gone after.
        waits = [(e.depends_on_ticket_id, why) for e, why in current.get(ticket.id, [])]
        dropped = {
            sibling_id: why
            for sibling_id, why in waits
            if dependencies.remove_dependency(ticket.id, sibling_id)
        }
        if not dropped:
            continue
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.DROPPED_OVERLAP_WAITS,
            stage_key=ticket.workflow_stage_key,
            reason=_sentence(ticket, dropped),
            evidence={"siblings": dropped},
        )
        session.commit()
        repaired += 1
    return repaired


OVERLAP_WAITS_STAND_ON_A_SHARED_FILE = Invariant(
    name="overlap_waits_stand_on_a_shared_file",
    ticket="blob-sprite-studio-218",
    statement=(
        "a ticket ordered after a sibling for overlapping files names a file that sibling "
        "names, and the sibling is not blocked or parked"
    ),
    detect=tickets_with_waits_to_drop,
    repair=drop_waits,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 24),
    expected_because=(
        "a sibling blocks, or either ticket is planned again, after the wait was linked; "
        "the wait was right when it was made"
    ),
)
