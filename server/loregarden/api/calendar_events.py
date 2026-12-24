"""Project runs and tickets into calendar events for chat primitives."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from loregarden.db.session import get_session
from loregarden.models.domain import AgentRun, QueuedRun, Ticket, Workspace
from loregarden.models.domain.enums import comparable_utc
from loregarden.services.waiting_board import open_waits, wake_on
from sqlmodel import Session, col, select

router = APIRouter(prefix="/workspaces", tags=["calendar"])


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _in_range(
    when: datetime | None,
    start: datetime | None,
    end: datetime | None,
    *,
    span: timedelta = timedelta(0),
) -> bool:
    """Whether `when` (lasting `span`) touches the range; an unknown time always does.

    SQLite returns naive datetimes and the range parses aware, so both are read
    as UTC instants before comparing: comparing them raw raised TypeError, and
    every ranged request (the chat calendar sends one) failed.
    """
    if when is None:
        return True
    moment = comparable_utc(when)
    return not ((start and moment + span < start) or (end and moment > end))


def _wake_events(
    session: Session, workspace_id: str, start: datetime | None, end: datetime | None
) -> list[dict]:
    """One `wake` event per open dated wait whose wake date falls in the range.

    A wake date given as a bare date goes out as that date, so the client puts
    it on that calendar day in the operator's zone rather than the UTC instant's.
    """
    events: list[dict] = []
    for wait, ticket in open_waits(session, workspace_id):
        if wait.wake_at is None:
            continue
        when = comparable_utc(wait.wake_at)
        day = wake_on(wait.wake_at)
        # A bare date is a whole day: it is in range if any of it is, so a range
        # drawn in a zone west of UTC still holds the wait on its first day.
        if not _in_range(when, start, end, span=timedelta(days=1) if day else timedelta(0)):
            continue
        events.append(
            {
                "id": f"wake-{wait.id}",
                "title": f"Wakes · {ticket.external_id}",
                "starts_at": day or _iso(when),
                "ends_at": None,
                "kind": "wake",
                "ticket_id": ticket.id,
                "description": wait.reason,
            }
        )
    return events


@router.get("/{slug}/calendar/events")
def list_calendar_events(
    slug: str,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    session: Session = Depends(get_session),
) -> list[dict]:
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if not workspace:
        raise HTTPException(404, "Workspace not found")

    start = _parse_iso(from_)
    end = _parse_iso(to)
    events: list[dict] = []

    runs = session.exec(
        select(AgentRun)
        .where(AgentRun.workspace_id == workspace.id)
        .order_by(col(AgentRun.created_at).desc())
        .limit(200)
    ).all()
    for run in runs:
        when = run.started_at or run.created_at
        if not _in_range(when, start, end):
            continue
        events.append(
            {
                "id": f"run-{run.id}",
                "title": f"{run.agent_id} · {run.stage_key or 'run'}",
                "starts_at": _iso(when),
                "ends_at": _iso(run.finished_at),
                "kind": "run",
                "ticket_id": run.ticket_id,
                "description": run.run_code,
            }
        )

    queued = session.exec(
        select(QueuedRun).where(QueuedRun.workspace_id == workspace.id).limit(100)
    ).all()
    for item in queued:
        when = item.created_at
        if not _in_range(when, start, end):
            continue
        events.append(
            {
                "id": f"queue-{item.id}",
                "title": f"Queued · {item.ticket_id}",
                "starts_at": _iso(when),
                "ends_at": None,
                "kind": "scheduled",
                "ticket_id": item.ticket_id,
                "description": "Queued parallel run",
            }
        )

    tickets = session.exec(
        select(Ticket)
        .where(Ticket.workspace_id == workspace.id)
        .order_by(col(Ticket.updated_at).desc())
        .limit(100)
    ).all()
    for ticket in tickets:
        when = ticket.updated_at or ticket.created_at
        if not _in_range(when, start, end):
            continue
        events.append(
            {
                "id": f"ticket-{ticket.id}",
                "title": ticket.title,
                "starts_at": _iso(when),
                "ends_at": None,
                "kind": "one_time",
                "ticket_id": ticket.id,
                "description": ticket.external_id,
            }
        )

    events.extend(_wake_events(session, workspace.id, start, end))
    events.sort(key=lambda e: e.get("starts_at") or "")
    return events
