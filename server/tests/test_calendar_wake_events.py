"""The calendar feed emits a `wake` event per open dated wait (lg-living-map-3463).

One workspace holds a wait of each kind that must and must not appear: an open
date-only wait, an open wait with a time of day, one past the range, a settled
one, an undated one, and a dated wait whose ticket is no longer parked.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from loregarden.api.calendar_events import list_calendar_events
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace, utcnow
from loregarden.models.domain.wait_tables import TicketWait, WaitKind, WaitSettlement
from sqlmodel import Session


def _ticket(session: Session, workspace: Workspace, name: str, state: TicketState) -> Ticket:
    ticket = Ticket(
        external_id=f"cw-{name}-{uuid4().hex[:6]}",
        workspace_id=workspace.id,
        title=name,
        state=state,
        work_item_type=WorkItemType.TASK,
    )
    session.add(ticket)
    session.commit()
    return ticket


def _wait(session: Session, ticket: Ticket, kind: WaitKind, reason: str, **fields) -> TicketWait:
    wait = TicketWait(ticket_id=ticket.id, kind=kind, reason=reason, created_by="test", **fields)
    session.add(wait)
    session.commit()
    return wait


@pytest.fixture
def workspace(db_session: Session) -> Workspace:
    ws = Workspace(slug=f"cw-{uuid4().hex[:8]}", name="calendar wakes", repo_path="/tmp/cw")
    db_session.add(ws)
    db_session.commit()
    return ws


@pytest.fixture
def seeded(db_session: Session, workspace: Workspace) -> dict[str, Ticket]:
    parked = TicketState.PARKED
    t = {
        name: _ticket(db_session, workspace, name, parked)
        for name in (
            "on_day",
            "at_time",
            "later",
            "settled",
            "undated",
            "first_day",
        )
    }
    t["woken"] = _ticket(db_session, workspace, "woken", TicketState.BACKLOG)
    jan = lambda day, hour=0, minute=0: datetime(2027, 1, day, hour, minute, tzinfo=timezone.utc)  # noqa: E731
    _wait(db_session, t["on_day"], WaitKind.DATE, "window closes", wake_at=jan(18))
    _wait(db_session, t["at_time"], WaitKind.DATE, "after the deploy", wake_at=jan(20, 15, 30))
    _wait(db_session, t["first_day"], WaitKind.DATE, "new year", wake_at=jan(1))
    _wait(
        db_session,
        t["later"],
        WaitKind.DATE,
        "next quarter",
        wake_at=datetime(2027, 4, 1, tzinfo=timezone.utc),
    )
    _wait(
        db_session,
        t["settled"],
        WaitKind.DATE,
        "already over",
        wake_at=jan(19),
        settled_at=utcnow(),
        settled_how=WaitSettlement.CLEARED,
    )
    _wait(db_session, t["undated"], WaitKind.PERSON, "needs a sign-off")
    # A wait left open on a ticket that is no longer parked is not a wake to come.
    _wait(db_session, t["woken"], WaitKind.DATE, "stale", wake_at=jan(21))
    return t


def _wakes(session: Session, workspace: Workspace, start: str | None, end: str | None) -> dict:
    events = list_calendar_events(workspace.slug, from_=start, to=end, session=session)
    return {e["ticket_id"]: e for e in events if e["kind"] == "wake"}


# Los Angeles' January: local midnight on the 1st is 08:00 UTC.
_JANUARY_WEST = ("2027-01-01T08:00:00Z", "2027-02-01T08:00:00Z")


def test_each_open_dated_wait_in_range_is_one_wake_event_with_its_ticket_and_reason(
    db_session, workspace, seeded
):
    wakes = _wakes(db_session, workspace, *_JANUARY_WEST)

    assert set(wakes) == {seeded[n].id for n in ("on_day", "at_time", "first_day")}
    on_day = wakes[seeded["on_day"].id]
    assert on_day["description"] == "window closes"
    assert on_day["id"].startswith("wake-")
    assert seeded["on_day"].external_id in on_day["title"]


def test_a_date_only_wake_goes_out_as_its_date_and_a_timed_one_as_its_instant(
    db_session, workspace, seeded
):
    wakes = _wakes(db_session, workspace, *_JANUARY_WEST)

    assert wakes[seeded["on_day"].id]["starts_at"] == "2027-01-18"
    assert wakes[seeded["at_time"].id]["starts_at"] == "2027-01-20T15:30:00+00:00"


def test_a_date_only_wake_on_the_first_stays_in_a_range_drawn_west_of_utc(
    db_session, workspace, seeded
):
    # Its UTC midnight is before the range starts; its day is not.
    assert seeded["first_day"].id in _wakes(db_session, workspace, *_JANUARY_WEST)


@pytest.mark.parametrize("name", ["settled", "undated", "later", "woken"])
def test_no_wake_event_for_a_settled_undated_out_of_range_or_unparked_wait(
    db_session, workspace, seeded, name
):
    assert seeded[name].id not in _wakes(db_session, workspace, *_JANUARY_WEST)


def test_with_no_range_every_open_dated_wait_is_a_wake_event(db_session, workspace, seeded):
    wakes = _wakes(db_session, workspace, None, None)

    assert set(wakes) == {seeded[n].id for n in ("on_day", "at_time", "first_day", "later")}


def test_a_ranged_request_reads_rows_sqlite_returns_naive(db_session, workspace, seeded):
    # The range parses aware and SQLite returns naive; comparing them raw raised
    # TypeError, so every ranged request failed (the chat calendar sends one).
    events = list_calendar_events(
        workspace.slug, from_="2000-01-01T00:00:00Z", to="2100-01-01T00:00:00Z", session=db_session
    )

    one_time = {e["ticket_id"] for e in events if e["kind"] == "one_time"}
    assert one_time >= {t.id for t in seeded.values()}
