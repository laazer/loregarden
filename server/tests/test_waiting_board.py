"""The Waiting page puts every wait in exactly one place (lg-living-map-3462).

One workspace is seeded with every source the page reads, plus some that must
stay off it. The test then reads where each one landed: a dated wait on the
calendar, an undated one in exactly one of three groups, and dependency edges
counted once per blocking ticket rather than once per dependent.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    BlockedOn,
    StageStatus,
    Ticket,
    TicketDependency,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.block_kinds import BlockKind
from loregarden.models.domain.wait_tables import TicketWait, WaitKind, WaitSettlement
from loregarden.services.blocked_on import blocked_on_map
from loregarden.services.operator_questions import ask_operator
from loregarden.services.waiting_board import waiting_board
from sqlmodel import Session
from tests.test_operator_questions import _request
from tests.test_operator_questions import (
    ticket_fixture as _ticket,  # noqa: F401 - registers `ticket`
)

_NOW = datetime(2027, 1, 18, 9, 0, tzinfo=timezone.utc)


#: A blocked stage a re-run could still clear; without one a work block is a person's.
_RETRYABLE = {"workflow_stage_key": "implement", "workflow_stage_status": StageStatus.BLOCKED}


def _make(session: Session, workspace_id: str, name: str, state: TicketState, **fields) -> Ticket:
    ticket = Ticket(
        external_id=f"wb-{name}-{uuid4().hex[:6]}",
        workspace_id=workspace_id,
        title=name,
        state=state,
        work_item_type=WorkItemType.TASK,
        **fields,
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
def seeded(db_session: Session, ticket: Ticket) -> dict[str, Ticket]:
    """A workspace holding every wait source once, and the rows that must stay off."""
    ws = ticket.workspace_id
    parked = TicketState.PARKED
    t: dict[str, Ticket] = {"questioned": ticket}
    t["dated"] = _make(db_session, ws, "dated", parked)
    _wait(
        db_session,
        t["dated"],
        WaitKind.DATE,
        "window closes",
        wake_at=datetime(2027, 1, 25, tzinfo=timezone.utc),
    )
    t["overdue"] = _make(db_session, ws, "overdue", parked)
    _wait(
        db_session,
        t["overdue"],
        WaitKind.DATE,
        "sweep missed it",
        wake_at=datetime(2027, 1, 10, 15, 30, tzinfo=timezone.utc),
    )
    t["person"] = _make(db_session, ws, "person", parked)
    _wait(db_session, t["person"], WaitKind.PERSON, "needs a sign-off")
    t["awaited"] = _make(db_session, ws, "awaited", TicketState.BACKLOG)
    t["ticket_wait"] = _make(db_session, ws, "ticket-wait", parked)
    _wait(
        db_session,
        t["ticket_wait"],
        WaitKind.TICKET,
        "needs the awaited work",
        waits_for_ticket_id=t["awaited"].id,
    )
    t["external"] = _make(db_session, ws, "external", parked)
    _wait(db_session, t["external"], WaitKind.EXTERNAL, "vendor fix")
    # A settled wait on a ticket that left parked: off the page.
    t["settled"] = _make(db_session, ws, "settled", TicketState.BACKLOG)
    _wait(
        db_session,
        t["settled"],
        WaitKind.PERSON,
        "done waiting",
        settled_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        settled_how=WaitSettlement.CLEARED,
    )
    blocked = TicketState.BLOCKED
    t["human"] = _make(
        db_session,
        ws,
        "human",
        blocked,
        block_kind=BlockKind.HUMAN_ACTION,
        blocking_issues="Rotate the deploy key\nthen rerun",
    )
    t["decision"] = _make(db_session, ws, "decision", blocked, block_kind=BlockKind.DECISION)
    t["on_tickets"] = _make(db_session, ws, "on-tickets", blocked, block_kind=BlockKind.TICKETS)
    # Blocked on its own work with a re-run left: an agent's to fix, not waiting on anyone.
    t["work"] = _make(db_session, ws, "work", blocked, block_kind=BlockKind.WORK, **_RETRYABLE)
    # One blocker holding two open dependents and a closed one; a second holding one.
    t["blocker"] = _make(db_session, ws, "blocker", TicketState.IN_PROGRESS)
    t["small_blocker"] = _make(db_session, ws, "small-blocker", TicketState.BACKLOG)
    t["done_blocker"] = _make(db_session, ws, "done-blocker", TicketState.DONE)
    dependents = [
        _make(db_session, ws, f"dependent-{i}", state)
        for i, state in enumerate([TicketState.BACKLOG, TicketState.BACKLOG, TicketState.DONE])
    ]
    for dependent in dependents:
        db_session.add(
            TicketDependency(ticket_id=dependent.id, depends_on_ticket_id=t["blocker"].id)
        )
    db_session.add(
        TicketDependency(ticket_id=dependents[0].id, depends_on_ticket_id=t["small_blocker"].id)
    )
    # A met edge: its prerequisite is done, so nothing waits on it.
    db_session.add(
        TicketDependency(ticket_id=dependents[1].id, depends_on_ticket_id=t["done_blocker"].id)
    )
    db_session.commit()
    ask_operator(db_session, ticket, _request())
    return t


def _workspace(session: Session, seeded: dict[str, Ticket]) -> Workspace:
    return session.get(Workspace, seeded["questioned"].workspace_id)


def _places(board: dict) -> dict[str, list[str]]:
    """Each row key → every place it appears on the board."""
    places: dict[str, list[str]] = {}
    for row in board["dated"]:
        places.setdefault(row["key"], []).append("dated")
    for group, rows in board["groups"].items():
        for row in rows:
            places.setdefault(row["key"], []).append(group)
    return places


def _where(board: dict, ticket: Ticket, source: str) -> list[str]:
    places = _places(board)
    keys = [
        row["key"]
        for row in [*board["dated"], *(r for rows in board["groups"].values() for r in rows)]
        if row["ticket"]["id"] == ticket.id and row["source"] == source
    ]
    return [place for key in dict.fromkeys(keys) for place in places[key]]


def test_every_wait_source_lands_in_exactly_one_place(db_session, seeded):
    workspace = _workspace(db_session, seeded)
    board = waiting_board(db_session, workspace, now=_NOW)

    assert all(len(where) == 1 for where in _places(board).values()), _places(board)
    expected = {
        ("dated", "wait"): ["dated"],
        ("overdue", "wait"): ["dated"],
        ("person", "wait"): ["you"],
        ("ticket_wait", "wait"): ["ticket"],
        ("external", "wait"): ["outside"],
        ("human", "blocked"): ["you"],
        ("decision", "blocked"): ["you"],
        ("on_tickets", "blocked"): ["ticket"],
        ("questioned", "question"): ["you"],
        ("blocker", "prerequisite"): ["ticket"],
        ("small_blocker", "prerequisite"): ["ticket"],
    }
    for (name, source), where in expected.items():
        assert _where(board, seeded[name], source) == where, (name, source)
    for absent in ("settled", "work", "done_blocker", "awaited"):
        assert _places_of_ticket(board, seeded[absent]) == [], absent


def _places_of_ticket(board: dict, ticket: Ticket) -> list[str]:
    rows = [*board["dated"], *(r for rows in board["groups"].values() for r in rows)]
    return [row["key"] for row in rows if row["ticket"]["id"] == ticket.id]


def test_dependency_edges_are_counted_per_blocker(db_session, seeded):
    board = waiting_board(db_session, _workspace(db_session, seeded), now=_NOW)

    blockers = [r for r in board["groups"]["ticket"] if r["source"] == "prerequisite"]
    assert [(r["ticket"]["id"], r["held_count"]) for r in blockers] == [
        (seeded["blocker"].id, 2),  # the closed dependent does not count
        (seeded["small_blocker"].id, 1),
    ], "one row per blocker, most held first"


def test_a_dated_wait_says_whether_it_is_overdue_and_its_bare_date(db_session, seeded):
    board = waiting_board(db_session, _workspace(db_session, seeded), now=_NOW)

    by_ticket = {row["ticket"]["id"]: row["wait"] for row in board["dated"]}
    overdue, ahead = by_ticket[seeded["overdue"].id], by_ticket[seeded["dated"].id]
    assert overdue["overdue"] is True and ahead["overdue"] is False
    assert board["overdue"] == 1
    assert [row["ticket"]["id"] for row in board["dated"]] == [
        seeded["overdue"].id,
        seeded["dated"].id,
    ], "earliest first"
    # Given as a bare date, so it goes out as one; a time of day stays an instant.
    assert ahead["wake_on"] == "2027-01-25"
    assert overdue["wake_on"] is None
    assert overdue["wake_at"] == "2027-01-10T15:30:00+00:00"


def test_a_blocked_row_reads_the_first_line_of_its_block(db_session, seeded):
    board = waiting_board(db_session, _workspace(db_session, seeded), now=_NOW)

    [human] = [r for r in board["groups"]["you"] if r["ticket"]["id"] == seeded["human"].id]
    assert human["text"] == "Rotate the deploy key"
    assert human["block_kind"] == "human_action"


@pytest.mark.parametrize("retryable", [False, True])
@pytest.mark.parametrize("kind", [None, *BlockKind])
def test_every_block_on_a_person_is_listed_once_under_you(db_session, ticket, kind, retryable):
    """The page kept its own list of a person's kinds, so `conflict` and spent work
    blocks were on nobody's list. Enumerated, so a new kind is covered on arrival."""
    fields = _RETRYABLE if retryable else {}
    blocked = _make(
        db_session, ticket.workspace_id, "b", TicketState.BLOCKED, block_kind=kind, **fields
    )
    answer = blocked_on_map(db_session, [blocked])[blocked.id]

    board = waiting_board(db_session, db_session.get(Workspace, ticket.workspace_id), now=_NOW)

    expected = {BlockedOn.PERSON: ["you"], BlockedOn.TICKETS: ["ticket"], BlockedOn.AGENT: []}
    assert _where(board, blocked, "blocked") == expected[answer]
    assert all(row["text"] for row in board["groups"]["you"])


def test_a_block_waiting_for_answers_is_listed_by_its_question_alone(db_session, ticket):
    ask_operator(db_session, ticket, _request())
    ticket.state, ticket.block_kind = TicketState.BLOCKED, BlockKind.ANSWERS
    db_session.add(ticket)
    db_session.commit()

    board = waiting_board(db_session, db_session.get(Workspace, ticket.workspace_id), now=_NOW)

    assert [r["source"] for r in board["groups"]["you"]] == ["question"]


def test_a_block_held_by_a_prerequisite_is_listed_by_its_blocker_alone(db_session, ticket):
    ws = ticket.workspace_id
    blocker = _make(db_session, ws, "blocker", TicketState.IN_PROGRESS)
    held = _make(db_session, ws, "held", TicketState.BLOCKED, block_kind=BlockKind.WORK)
    db_session.add(TicketDependency(ticket_id=held.id, depends_on_ticket_id=blocker.id))
    db_session.commit()

    board = waiting_board(db_session, db_session.get(Workspace, ws), now=_NOW)

    assert _places_of_ticket(board, held) == []
    assert _where(board, blocker, "prerequisite") == ["ticket"]


def test_the_endpoint_serves_the_board_and_refuses_an_unknown_workspace(client):
    assert client.get("/api/workspaces/loregarden/waiting").status_code == 200
    assert client.get("/api/workspaces/no-such-place/waiting").status_code == 404


def test_wake_now_wakes_the_ticket_and_refuses_a_second_wake(client, db_session):
    milestone_id = next(
        t["id"]
        for t in client.get("/api/tickets?workspace=loregarden").json()
        if t["work_item_type"] == "milestone"
    )
    created = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": "wake me",
            "acceptance_criteria": ["It works."],
            "work_item_type": "bug",
            "parent_ticket_id": milestone_id,
            "description": "Wake-now fixture.",
        },
    ).json()
    parked = client.patch(
        f"/api/tickets/{created['id']}", json={"state": "parked", "wait_reason": "a person owes it"}
    )
    assert parked.status_code == 200, parked.text
    [row] = [
        r
        for r in client.get("/api/workspaces/loregarden/waiting").json()["groups"]["you"]
        if r["ticket"]["id"] == created["id"]
    ]

    woke = client.post(f"/api/waits/{row['wait']['id']}/wake")

    assert woke.status_code == 200, woke.text
    assert woke.json()["state"] == "backlog"
    db_session.expire_all()
    wait = db_session.get(TicketWait, row["wait"]["id"])
    assert wait.settled_how is WaitSettlement.WOKEN
    again = client.post(f"/api/waits/{row['wait']['id']}/wake")
    assert again.status_code == 409
    assert "Nothing to wake" in again.json()["detail"]
