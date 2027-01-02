"""A wait that clears by itself wakes its ticket (lg-living-map-3461).

`lg-adopt-from-3458` waits for 2027-01-18. Before this sweep that date was
recorded and nothing read it. These tests run the sweep against a fixed clock:
a due date wait wakes its ticket to the backlog and says so, a wait due later
is left, a ticket wait wakes when its ticket is done, nothing is started, and a
row that cannot be woken is skipped without stopping the rest.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import pytest
from loregarden.models.domain import (
    DomainEvent,
    EventType,
    OrchestrationRun,
    OrchestratorDecision,
    QueuedRun,
    Ticket,
    TicketState,
)
from loregarden.models.domain.wait_tables import TicketWait, WaitSettlement
from loregarden.services import wait_wake
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.wait_wake import wake_due_waits
from sqlmodel import Session, col, func, select

_NOW = datetime(2027, 1, 18, 9, 0, tzinfo=timezone.utc)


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
            "description": "Wake fixture.",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _park(client, db_session: Session, title: str, **wait: str) -> Ticket:
    created = _new_ticket(client, title)
    res = client.patch(f"/api/tickets/{created['id']}", json={"state": "parked", **wait})
    assert res.status_code == 200, res.text
    db_session.expire_all()
    return db_session.get(Ticket, created["id"])


def _wait(db_session: Session, ticket_id: str) -> TicketWait:
    db_session.expire_all()
    [row] = db_session.exec(select(TicketWait).where(TicketWait.ticket_id == ticket_id)).all()
    return row


def _decisions(db_session: Session, ticket_id: str) -> list[dict]:
    db_session.expire_all()
    events = db_session.exec(
        select(DomainEvent).where(
            DomainEvent.ticket_id == ticket_id,
            DomainEvent.type == EventType.ORCHESTRATOR_DECISION,
        )
    ).all()
    return [json.loads(e.payload_json) for e in events]


def _runs_started(db_session: Session) -> tuple[int, int]:
    orchestrations = db_session.exec(select(func.count()).select_from(OrchestrationRun)).one()
    queued = db_session.exec(select(func.count()).select_from(QueuedRun)).one()
    return orchestrations, queued


@pytest.fixture
def due_and_tomorrow(client, db_session):
    """One ticket whose wake date is today, one whose is tomorrow, with _NOW as today."""
    due = _park(
        client,
        db_session,
        "due today",
        wait_reason="The 30-day window closes",
        wake_at="2027-01-18",
    )
    later = _park(
        client,
        db_session,
        "due tomorrow",
        wait_reason="Not yet",
        wake_at="2027-01-19",
    )
    return due, later


# --- AC1: a due date wait wakes; tomorrow's does not; nothing starts ------------------


def test_a_due_date_wait_wakes_its_ticket_and_says_so(db_session, due_and_tomorrow):
    due, later = due_and_tomorrow
    before = _runs_started(db_session)

    woken = wake_due_waits(db_session, now=_NOW)

    assert woken == [due.external_id]
    db_session.expire_all()
    ticket = db_session.get(Ticket, due.id)
    assert ticket.state is TicketState.BACKLOG
    assert ticket.state_locked is False, "a woken ticket goes back to the workflow"
    wait = _wait(db_session, due.id)
    assert wait.settled_how is WaitSettlement.WOKEN and wait.settled_at is not None
    [decision] = [
        d
        for d in _decisions(db_session, due.id)
        if d["decision"] == OrchestratorDecision.WOKE_ON_DATE.value
    ]
    assert decision["reason"] == f"woke: {due.external_id} — The 30-day window closes"

    assert db_session.get(Ticket, later.id).state is TicketState.PARKED
    assert _wait(db_session, later.id).settled_at is None
    assert _runs_started(db_session) == before, "waking must start no run"


# --- AC2: a ticket wait wakes once its ticket is done ---------------------------------


def test_a_ticket_wait_wakes_when_its_awaited_ticket_is_done(client, db_session):
    awaited = _new_ticket(client, "the awaited work")
    waiting = _park(
        client,
        db_session,
        "waits for that",
        wait_reason="Needs the awaited work first",
        waits_for=awaited["id"],
    )

    assert wake_due_waits(db_session, now=_NOW) == [], "not done yet: nothing wakes"

    # The sweep reads only the awaited ticket's state; how it closed is not its business.
    db_session.expire_all()
    row = db_session.get(Ticket, awaited["id"])
    row.state = TicketState.DONE
    db_session.add(row)
    db_session.commit()

    assert wake_due_waits(db_session, now=_NOW) == [waiting.external_id]
    db_session.expire_all()
    assert db_session.get(Ticket, waiting.id).state is TicketState.BACKLOG
    assert _wait(db_session, waiting.id).settled_how is WaitSettlement.REACHED
    assert any(
        d["decision"] == OrchestratorDecision.WOKE_ON_AWAITED_TICKET.value
        for d in _decisions(db_session, waiting.id)
    )


# --- AC3: a bad row is logged and skipped; a second sweep changes nothing -------------


def test_a_row_it_cannot_wake_is_logged_and_the_sweep_goes_on(
    client, db_session, monkeypatch, caplog
):
    broken = _park(client, db_session, "cannot wake", wait_reason="r", wake_at="2027-01-10")
    fine = _park(client, db_session, "wakes fine", wait_reason="r", wake_at="2027-01-11")
    real_choose = wait_wake.choose

    def choose_failing_for_broken(session, ticket, target, **kw):
        if ticket.id == broken.id:
            raise RuntimeError("simulated bad row")
        return real_choose(session, ticket, target, **kw)

    monkeypatch.setattr(wait_wake, "choose", choose_failing_for_broken)
    with caplog.at_level(logging.WARNING, logger=wait_wake.__name__):
        woken = wake_due_waits(db_session, now=_NOW)

    assert woken == [fine.external_id]
    [record] = [r for r in caplog.records if "could not wake" in r.getMessage()]
    assert record.levelno == logging.WARNING and broken.id in record.getMessage()
    db_session.expire_all()
    assert db_session.get(Ticket, broken.id).state is TicketState.PARKED
    assert _wait(db_session, broken.id).settled_at is None, "the failed row rolled back whole"


def test_a_second_sweep_over_the_same_rows_changes_nothing(db_session, due_and_tomorrow):
    due, later = due_and_tomorrow
    wake_due_waits(db_session, now=_NOW)
    db_session.expire_all()
    waits = {w.id: (w.settled_at, w.settled_how) for w in db_session.exec(select(TicketWait))}
    decisions = len(_decisions(db_session, due.id))

    assert wake_due_waits(db_session, now=_NOW) == []

    db_session.expire_all()
    assert {
        w.id: (w.settled_at, w.settled_how) for w in db_session.exec(select(TicketWait))
    } == waits
    assert len(_decisions(db_session, due.id)) == decisions
    assert db_session.get(Ticket, later.id).state is TicketState.PARKED


def test_the_sweep_runs_on_the_reconcile_timer():
    names = [step.name for step in PERIODIC_STEPS]
    assert "wake_due_waits" in names
    # After the invariant that gives every parked ticket a wait to read.
    assert names.index("wake_due_waits") > names.index("parked_tickets_have_an_open_wait")


def test_person_and_external_waits_never_wake_by_themselves(client, db_session):
    person = _park(client, db_session, "a person owes it", wait_reason="Needs a sign-off")
    external = _park(
        client,
        db_session,
        "a vendor owes it",
        wait_reason="Vendor fix",
        wait_kind="external",
    )

    assert wake_due_waits(db_session, now=datetime(2099, 1, 1, tzinfo=timezone.utc)) == []
    db_session.expire_all()
    assert db_session.get(Ticket, person.id).state is TicketState.PARKED
    assert db_session.get(Ticket, external.id).state is TicketState.PARKED
    assert not db_session.exec(
        select(TicketWait).where(
            col(TicketWait.ticket_id).in_([person.id, external.id]),
            col(TicketWait.settled_at).is_not(None),
        )
    ).all()
