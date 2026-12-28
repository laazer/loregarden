"""What a parked ticket waits for: starting, replacing and settling its one open wait.

`ticket_state_service` is the only caller that starts or settles a wait as part
of a state move. Parking goes through `choose`, which refuses without a wait;
leaving `parked` by any path goes through `_write`, which settles the open
one. That way "parked" and "has an open wait" cannot drift apart through a
writer that forgot (lg-living-map-3460). `replace_wait` is the one call outside
a move, for editing the wait on a ticket that stays parked.

`park_wait` turns what an edge received (strings from MCP or the page) into a
validated `ParkWait`, so every writer refuses a bad wait in the same words.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timezone

from loregarden.models.domain import Ticket, TicketState, utcnow
from loregarden.models.domain.enums import comparable_utc
from loregarden.models.domain.wait_tables import ParkWait, TicketWait, WaitKind, WaitSettlement
from loregarden.services.operator_clock import operator_today
from loregarden.services.tickets.pull_request_ref import (
    PullRequestRefError,
    parse_pull_request_ref,
)
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


class WaitRefused(ValueError):
    """A wait the edge cannot record: no reason, a kind missing what it needs, a past date."""


def open_wait(session: Session, ticket_id: str) -> TicketWait | None:
    """The ticket's open wait, or None."""
    return session.exec(
        select(TicketWait).where(
            TicketWait.ticket_id == ticket_id, col(TicketWait.settled_at).is_(None)
        )
    ).first()


def awaited_pull_request(session: Session, ticket: Ticket) -> TicketWait | None:
    """The open wait that parks ``ticket`` on a pull request, or None."""
    if ticket.state is not TicketState.PARKED:
        return None
    wait = open_wait(session, ticket.id)
    return wait if wait is not None and wait.waits_for_pr else None


def bare_wake_date(wake_at: datetime) -> date | None:
    """The date a wake date was given as, if it was given as a bare date.

    A bare date is stored as that date at 00:00 UTC (`parse_wake_at`); it
    means the whole day where the operator is, not that UTC instant.
    """
    moment = comparable_utc(wake_at)
    return moment.date() if moment.time() == time(0) else None


def wake_has_arrived(wake_at: datetime, now: datetime) -> bool:
    """Whether a wake date has come: a bare date once that day has begun for
    the operator, a date-time once its instant has passed."""
    day = bare_wake_date(wake_at)
    if day is not None:
        return day <= operator_today(now)
    return comparable_utc(wake_at) <= comparable_utc(now)


def parse_wake_at(value: str, *, now: datetime | None = None) -> datetime:
    """An ISO date or date-time, as an aware UTC instant that has not arrived yet.

    A bare date is stored as that date at 00:00 UTC and means that day where
    the operator is (`bare_wake_date`). A wake date that has already arrived
    is refused, because a wait whose wake date is behind it is a mistake: the
    ticket would come back on the next sweep.
    """
    text = value.strip()
    try:
        if len(text) == 10:
            parsed = datetime.combine(date.fromisoformat(text), time(), tzinfo=timezone.utc)
        else:
            parsed = comparable_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError as exc:
        raise WaitRefused(
            f"wake_at {value!r} is not an ISO date (2027-01-18) or date-time (2027-01-18T09:00:00Z)"
        ) from exc
    if wake_has_arrived(parsed, now or utcnow()):
        raise WaitRefused(f"wake_at {value!r} has already passed; give a date still ahead")
    return parsed


def parse_wait_kind(value: str) -> WaitKind:
    """A wait kind an edge received as text, or the refusal naming the choices."""
    try:
        return WaitKind(value.strip())
    except ValueError as exc:
        choices = ", ".join(member.value for member in WaitKind)
        raise WaitRefused(f"wait_kind {value!r} is not one of: {choices}") from exc


def park_wait(
    *,
    reason: str | None,
    kind: WaitKind | None = None,
    wake_at: str | None = None,
    waits_for_ticket_id: str | None = None,
    waits_for_pr: str | None = None,
    parking_ticket_id: str = "",
    now: datetime | None = None,
) -> ParkWait:
    """Validate what a writer said about why it parks a ticket.

    The kind defaults from what was given: a pull request makes it `external`, a
    wake date `date`, a ticket `ticket`, and none of them `person`. An explicit
    kind must have what it needs: `date` a wake date, `ticket` a ticket. A pull
    request goes with no kind but `external`, since only that one is checked.
    """
    text = (reason or "").strip()
    if not text:
        raise WaitRefused(
            "parking needs a wait_reason: say what the ticket is waiting for "
            "(a date, another ticket, a person, or something outside loregarden)"
        )
    when = parse_wake_at(wake_at, now=now) if wake_at and wake_at.strip() else None
    target = (waits_for_ticket_id or "").strip() or None
    if target is not None and target == parking_ticket_id:
        raise WaitRefused("a ticket cannot wait for itself; waits_for names a different ticket")
    pull_request = _named_pull_request(waits_for_pr)
    if pull_request is not None:
        if target is not None:
            raise WaitRefused(
                "a wait names a ticket or a pull request, not both; link the ticket as a "
                "dependency instead"
            )
        if kind not in (None, WaitKind.EXTERNAL):
            raise WaitRefused(f"a wait on a pull request is 'external', not {kind.value!r}")
        kind = WaitKind.EXTERNAL
    resolved = _wait_kind(kind, when, target)
    return ParkWait(
        kind=resolved,
        reason=text,
        wake_at=when,
        waits_for_ticket_id=target,
        waits_for_pr=pull_request,
    )


def _named_pull_request(text: str | None) -> str | None:
    """The canonical text of the pull request an edge named, or None for none."""
    if text is None or not text.strip():
        return None
    try:
        return str(parse_pull_request_ref(text))
    except PullRequestRefError as exc:
        raise WaitRefused(f"waits_for_pr: {exc}") from exc


def _wait_kind(kind: WaitKind | None, when: datetime | None, target: str | None) -> WaitKind:
    if kind is not None:
        resolved = kind
    elif when is not None:
        resolved = WaitKind.DATE
    elif target is not None:
        resolved = WaitKind.TICKET
    else:
        resolved = WaitKind.PERSON
    if resolved is WaitKind.DATE and when is None:
        raise WaitRefused("a date wait needs wake_at: the day to look at the ticket again")
    if resolved is WaitKind.TICKET and target is None:
        raise WaitRefused("a ticket wait needs waits_for: the ticket it is waiting for")
    return resolved


def start_wait(session: OrmSession, ticket: Ticket, wait: ParkWait, *, actor: str) -> TicketWait:
    """Record ``wait`` as the ticket's open wait. The caller commits.

    Takes SQLAlchemy's session, not SQLModel's: a state move finds its session
    with `object_session`, and this only adds a row.
    """
    row = TicketWait(
        ticket_id=ticket.id,
        kind=wait.kind,
        reason=wait.reason,
        wake_at=wait.wake_at,
        waits_for_ticket_id=wait.waits_for_ticket_id,
        waits_for_pr=wait.waits_for_pr,
        created_by=actor,
    )
    session.add(row)
    return row


def replace_wait(session: Session, ticket: Ticket, wait: ParkWait, *, actor: str) -> TicketWait:
    """Edit what a parked ticket waits for: settle the open wait as cleared, start ``wait``.

    Two rows rather than an update, so the record keeps what the ticket was
    first parked for. Flushed between the two, because the partial unique index
    allows one open wait per ticket and SQLAlchemy may order the insert first.
    """
    before = settle_open_wait(session, ticket, WaitSettlement.CLEARED)
    session.flush()
    row = start_wait(session, ticket, wait, actor=actor)
    if before is not None and row.waits_for_pr and row.waits_for_pr == before.waits_for_pr:
        # Still the same wait, reworded. Its start decides which of a branch's
        # pull requests can end it, so a new one would miss a merge since.
        row.created_at = before.created_at
        row.pr_state = before.pr_state
        row.pr_url = before.pr_url
        row.pr_title = before.pr_title
        row.pr_detail = before.pr_detail
        row.pr_checked_at = before.pr_checked_at
    return row


def settle_open_wait(session: Session, ticket: Ticket, how: WaitSettlement) -> TicketWait | None:
    """Settle the ticket's open wait, if it has one. The caller commits."""
    row = open_wait(session, ticket.id)
    if row is None:
        return None
    row.settled_at = utcnow()
    row.settled_how = how
    session.add(row)
    logger.info(
        "Ticket %s: wait settled %s (%s: %s)",
        ticket.external_id or ticket.id,
        how.value,
        row.kind.value,
        row.reason,
    )
    return row
