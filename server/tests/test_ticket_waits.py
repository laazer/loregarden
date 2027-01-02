"""A parked ticket says what it is waiting for (lg-living-map-3460).

Until this, parking stored the state and nothing else. `lg-adopt-from-3458` was
parked until a measurement window closed on 2027-01-18, and that date lived
only in its description, where nothing could read it. These tests pin the three
halves of the fix: every writer refuses to park without a reason, every exit
from parked settles the wait, and a ticket parked before waits existed gets one
from the migration or the invariant.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from loregarden.db.versions.ticket_waits import m_ticket_waits
from loregarden.models.domain import Ticket, TicketState
from loregarden.models.domain.wait_tables import (
    UNRECORDED_WAIT_REASON,
    ParkWait,
    TicketWait,
    WaitKind,
    WaitSettlement,
)
from loregarden.services.ticket_wait_invariant import (
    PARKED_TICKETS_HAVE_AN_OPEN_WAIT,
    parked_tickets_without_a_wait,
    record_unrecorded_waits,
)
from loregarden.services.tickets.ticket_state_service import WaitRequired, choose
from loregarden.services.tickets.ticket_waits import WaitRefused, open_wait, park_wait
from sqlmodel import Session, col, select
from tests.mcp_helpers import call_mcp

_REASON = "Waits for the 30-day window after the change to close"
_AHEAD = (datetime.now(timezone.utc) + timedelta(days=27)).date().isoformat()


def _new_ticket(client, title: str) -> dict:
    milestone_id = next(
        t["id"]
        for t in client.get("/api/tickets?workspace=loregarden").json()
        if t["work_item_type"] == "milestone"
    )
    res = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": title,
            "acceptance_criteria": ["It works."],
            "work_item_type": "bug",
            "parent_ticket_id": milestone_id,
            "description": "Wait fixture.",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _park_through_mcp(client, ticket_id: str, **wait: str) -> tuple[bool, str]:
    body = call_mcp(
        client, "loregarden_update_ticket", {"ticket_id": ticket_id, "state": "parked", **wait}
    )
    result = body["result"]
    return not result.get("isError"), result["content"][0]["text"]


def _park_through_rest(client, ticket_id: str, **wait: str) -> tuple[bool, str]:
    res = client.patch(f"/api/tickets/{ticket_id}", json={"state": "parked", **wait})
    return res.status_code == 200, res.text


_WRITERS = {"mcp": _park_through_mcp, "rest": _park_through_rest}


def _waits(session: Session, ticket_id: str) -> list[TicketWait]:
    session.expire_all()
    return list(
        session.exec(
            select(TicketWait)
            .where(TicketWait.ticket_id == ticket_id)
            .order_by(col(TicketWait.created_at))
        ).all()
    )


def _state(client, ticket_id: str) -> str:
    return client.get(f"/api/tickets/{ticket_id}").json()["state"]


# --- AC1: parking needs a reason, at every writer ---------------------------------


@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_every_writer_refuses_to_park_without_a_wait_reason(client, db_session, writer):
    ticket = _new_ticket(client, f"no reason via {writer}")

    ok, said = _WRITERS[writer](client, ticket["id"])

    assert not ok
    assert "wait_reason" in said
    assert _state(client, ticket["id"]) == "backlog"
    assert _waits(db_session, ticket["id"]) == []


@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_parking_with_a_reason_and_a_wake_date_stores_one_open_wait(client, db_session, writer):
    ticket = _new_ticket(client, f"dated via {writer}")

    ok, said = _WRITERS[writer](client, ticket["id"], wait_reason=_REASON, wake_at=_AHEAD)

    assert ok, said
    assert _state(client, ticket["id"]) == "parked"
    [wait] = _waits(db_session, ticket["id"])
    assert (wait.kind, wait.reason, wait.settled_at) == (WaitKind.DATE, _REASON, None)
    assert wait.wake_at is not None and wait.wake_at.date().isoformat() == _AHEAD


@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_parking_with_a_reason_alone_is_a_person_wait(client, db_session, writer):
    ticket = _new_ticket(client, f"person via {writer}")

    ok, said = _WRITERS[writer](client, ticket["id"], wait_reason="Needs an operator's sign-off")

    assert ok, said
    [wait] = _waits(db_session, ticket["id"])
    assert (wait.kind, wait.wake_at, wait.waits_for_ticket_id) == (WaitKind.PERSON, None, None)


def test_a_ticket_wait_resolves_the_external_id_it_names(client, db_session):
    awaited = _new_ticket(client, "the prerequisite")
    ticket = _new_ticket(client, "waits for a ticket")

    ok, said = _park_through_mcp(
        client, ticket["id"], wait_reason="Needs its API first", waits_for=awaited["external_id"]
    )

    assert ok, said
    [wait] = _waits(db_session, ticket["id"])
    assert (wait.kind, wait.waits_for_ticket_id) == (WaitKind.TICKET, awaited["id"])


def test_a_wait_sent_with_another_state_is_refused_before_anything_moves(client, db_session):
    ticket = _new_ticket(client, "stray wait")

    res = client.patch(
        f"/api/tickets/{ticket['id']}",
        json={"state": "in_progress", "wait_reason": _REASON, "title": "renamed"},
    )

    assert res.status_code == 400, res.text
    assert "a wait goes with state 'parked'" in res.text
    detail = client.get(f"/api/tickets/{ticket['id']}").json()
    assert (detail["state"], detail["title"]) == ("backlog", "stray wait")
    assert _waits(db_session, ticket["id"]) == []


def test_a_wait_sent_to_a_parked_ticket_replaces_the_open_one(client, db_session):
    ticket = _new_ticket(client, "rescheduled")
    assert _park_through_rest(client, ticket["id"], wait_reason="First reason")[0]

    res = client.patch(
        f"/api/tickets/{ticket['id']}", json={"wait_reason": _REASON, "wake_at": _AHEAD}
    )

    assert res.status_code == 200, res.text
    first, second = _waits(db_session, ticket["id"])
    assert (first.reason, first.settled_how) == ("First reason", WaitSettlement.CLEARED)
    assert (second.reason, second.kind, second.settled_at) == (_REASON, WaitKind.DATE, None)
    assert _state(client, ticket["id"]) == "parked"


@pytest.mark.parametrize(
    ("given", "refusal"),
    [
        ({"reason": "  "}, "needs a wait_reason"),
        ({"reason": "r", "wake_at": "2020-01-01"}, "already passed"),
        ({"reason": "r", "wake_at": "next tuesday"}, "not an ISO date"),
        ({"reason": "r", "kind": WaitKind.DATE}, "needs wake_at"),
        ({"reason": "r", "kind": WaitKind.TICKET}, "needs waits_for"),
        ({"reason": "r", "waits_for_ticket_id": "t1"}, "cannot wait for itself"),
    ],
)
def test_park_wait_refuses_a_wait_it_cannot_record(given, refusal):
    with pytest.raises(WaitRefused, match=refusal):
        park_wait(parking_ticket_id="t1", **given)


def test_an_unknown_wait_kind_is_refused_at_the_edge(client):
    ticket = _new_ticket(client, "unknown kind")

    ok, said = _park_through_mcp(client, ticket["id"], wait_reason="r", wait_kind="someday")

    assert not ok
    assert "is not one of: date, ticket, person, external" in said


def test_a_bare_wake_date_is_the_start_of_that_day_in_utc():
    now = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)

    wait = park_wait(reason="r", wake_at="2027-01-18", now=now)

    assert wait.wake_at == datetime(2027, 1, 18, tzinfo=timezone.utc)
    assert wait.kind is WaitKind.DATE


# --- AC2: every exit from parked settles the wait ----------------------------------


@pytest.fixture
def parked(client, db_session) -> Ticket:
    created = _new_ticket(client, "parked for an exit")
    ok, said = _park_through_rest(client, created["id"], wait_reason=_REASON)
    assert ok, said
    db_session.expire_all()
    return db_session.get(Ticket, created["id"])


@pytest.mark.parametrize(
    ("target", "how", "expected"),
    [
        (TicketState.BACKLOG, WaitSettlement.CLEARED, WaitSettlement.CLEARED),
        (TicketState.BACKLOG, WaitSettlement.WOKEN, WaitSettlement.WOKEN),
        (TicketState.IN_PROGRESS, WaitSettlement.CLEARED, WaitSettlement.CLEARED),
        (TicketState.DONE, WaitSettlement.CLEARED, WaitSettlement.CLEARED),
        (TicketState.WONT_DO, WaitSettlement.CLEARED, WaitSettlement.CLEARED),
    ],
    ids=["manual", "wake", "started", "done", "wont_do"],
)
def test_every_exit_from_parked_settles_the_open_wait(db_session, parked, target, how, expected):
    choose(db_session, parked, target, actor="test", wait_settled=how)
    db_session.commit()

    assert open_wait(db_session, parked.id) is None
    [wait] = _waits(db_session, parked.id)
    assert wait.settled_how is expected and wait.settled_at is not None


def test_a_manual_state_change_through_the_api_settles_the_wait(client, db_session, parked):
    res = client.patch(f"/api/tickets/{parked.id}", json={"state": "backlog"})

    assert res.status_code == 200, res.text
    [wait] = _waits(db_session, parked.id)
    assert wait.settled_how is WaitSettlement.CLEARED


def test_no_ticket_that_is_not_parked_keeps_an_open_wait(client, db_session, parked):
    """The property the exits add up to, over every ticket in the test database."""
    client.patch(f"/api/tickets/{parked.id}", json={"state": "wont_do"})
    db_session.expire_all()

    stray = db_session.exec(
        select(Ticket.external_id)
        .join(TicketWait, col(TicketWait.ticket_id) == col(Ticket.id))
        .where(col(TicketWait.settled_at).is_(None), Ticket.state != TicketState.PARKED)
    ).all()
    assert stray == []


def test_choose_refuses_to_park_without_a_wait(db_session, client):
    created = _new_ticket(client, "internal writer")
    ticket = db_session.get(Ticket, created["id"])

    with pytest.raises(WaitRequired):
        choose(db_session, ticket, TicketState.PARKED, actor="test")

    choose(
        db_session,
        ticket,
        TicketState.PARKED,
        actor="test",
        wait=ParkWait(kind=WaitKind.EXTERNAL, reason="Upstream fix"),
    )
    db_session.commit()
    assert open_wait(db_session, ticket.id).kind is WaitKind.EXTERNAL


# --- AC3: tickets parked before waits existed --------------------------------------


@pytest.fixture
def parked_without_a_wait(client, db_session) -> Ticket:
    """A ticket parked the way a build before this one parked it: the state alone."""
    created = _new_ticket(client, "parked before waits")
    ticket = db_session.get(Ticket, created["id"])
    ticket.state = TicketState.PARKED
    db_session.add(ticket)
    db_session.commit()
    return ticket


def test_the_migration_gives_a_parked_ticket_a_not_recorded_wait(db_session, parked_without_a_wait):
    connection = db_session.connection()
    m_ticket_waits(connection)
    db_session.commit()

    [wait] = _waits(db_session, parked_without_a_wait.id)
    assert (wait.kind, wait.reason, wait.created_by) == (
        WaitKind.PERSON,
        UNRECORDED_WAIT_REASON,
        "migration",
    )
    m_ticket_waits(db_session.connection())
    db_session.commit()
    assert len(_waits(db_session, parked_without_a_wait.id)) == 1


def test_the_invariant_finds_and_repairs_a_parked_ticket_without_a_wait(
    db_session, parked_without_a_wait
):
    found = parked_tickets_without_a_wait(db_session)
    assert parked_without_a_wait.id in {v.subject_id for v in found}

    assert record_unrecorded_waits(db_session, found) == len(found)

    assert parked_tickets_without_a_wait(db_session) == []
    assert open_wait(db_session, parked_without_a_wait.id).reason == UNRECORDED_WAIT_REASON
    assert PARKED_TICKETS_HAVE_AN_OPEN_WAIT.repair is record_unrecorded_waits
