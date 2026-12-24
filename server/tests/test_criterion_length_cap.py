"""A criterion is written at most `MAX_CRITERION_CHARS` long, on every writer.

The 12-criterion cap moved growth into the criteria: average length doubled the
month it landed. This holds each new or edited criterion to one behaviour.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from loregarden.models.domain import Ticket, UpdateTicketRequest, WorkItemType, Workspace
from loregarden.services.acceptance_criteria import (
    MAX_CRITERION_CHARS,
    CriterionLengthError,
    guard_criteria_growth,
    load_criteria,
    serialize_criteria,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, select
from tests.factories import make_ticket

AT_CAP = "c" * MAX_CRITERION_CHARS
PAST_CAP = "p" * (MAX_CRITERION_CHARS + 1)


@pytest.fixture(name="ws")
def ws_fixture(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
        milestone = make_ticket(
            session,
            workspace_id=ws.id,
            external_id="len-m-1",
            work_item_type=WorkItemType.MILESTONE,
        )
        return SimpleNamespace(id=ws.id, slug=ws.slug, milestone_id=milestone.id)


def test_a_criterion_at_the_cap_is_written():
    guard_criteria_growth([], [AT_CAP])


def test_a_new_criterion_past_the_cap_is_refused_and_nothing_is_written(isolated_db, ws):
    with Session(isolated_db) as session:
        before = len(session.exec(select(Ticket)).all())
        with pytest.raises(CriterionLengthError, match="one behaviour a test can pin"):
            TicketService(session).create_ticket(
                workspace_slug=ws.slug,
                title="too long",
                work_item_type=WorkItemType.FEATURE,
                parent_ticket_id=ws.milestone_id,
                acceptance_criteria=["short", PAST_CAP],
            )
        session.rollback()
        assert len(session.exec(select(Ticket)).all()) == before


def test_an_edit_that_lengthens_a_criterion_past_the_cap_is_refused(isolated_db, ws):
    with Session(isolated_db) as session:
        ticket = make_ticket(
            session, workspace_id=ws.id, external_id="len-1", parent_ticket_id=ws.milestone_id
        )
        orch = OrchestrationService(session)
        orch.update_ticket_manual(ticket, UpdateTicketRequest(acceptance_criteria=["a", "b"]))
        with pytest.raises(CriterionLengthError):
            orch.update_ticket_manual(
                ticket, UpdateTicketRequest(acceptance_criteria=["a", "b " + PAST_CAP])
            )
        session.refresh(ticket)
        assert load_criteria(ticket.acceptance_criteria_json) == ["a", "b"]


def test_a_long_criterion_stored_before_the_cap_stays_and_the_others_stay_editable(isolated_db, ws):
    with Session(isolated_db) as session:
        ticket = make_ticket(
            session, workspace_id=ws.id, external_id="len-2", parent_ticket_id=ws.milestone_id
        )
        ticket.acceptance_criteria_json = serialize_criteria([PAST_CAP, "old"])
        session.add(ticket)
        session.commit()
        OrchestrationService(session).update_ticket_manual(
            ticket, UpdateTicketRequest(acceptance_criteria=[PAST_CAP, "reworded"])
        )
        session.refresh(ticket)
        assert load_criteria(ticket.acceptance_criteria_json) == [PAST_CAP, "reworded"]


def test_the_patch_endpoint_returns_a_structured_length_detail(client):
    milestone_id = next(
        t["id"]
        for t in client.get("/api/tickets?workspace=loregarden").json()
        if t["work_item_type"] == "milestone"
    )
    res = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": "length target",
            "work_item_type": "feature",
            "parent_ticket_id": milestone_id,
            "acceptance_criteria": [PAST_CAP],
        },
    )
    assert res.status_code == 400, res.text
    detail = res.json()["detail"]
    assert detail["error"] == "criterion_length_cap"
    assert detail["cap"] == MAX_CRITERION_CHARS
    assert detail["after"] == MAX_CRITERION_CHARS + 1
    assert "Nothing was saved" in detail["message"]
