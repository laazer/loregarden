"""A ticket is finished only when its work is on main and every criterion was answered for."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from loregarden.agents.ticket_drive_prompt import ticket_drive_blocks
from loregarden.models.domain import PersonJudgment, Ticket, TicketState, Workspace
from loregarden.services.criterion_ledger import settle_met, settle_person
from loregarden.services.ticket_done_check import NAMED, done_check_lines, ticket_done_check
from loregarden.services.triage_service import build_triage_prompt
from loregarden.testing.factories import make_ticket
from sqlmodel import Session, select

CRITERIA = ["the button saves", "the toast reads well", "the export streams"]


@pytest.fixture
def workspace(db_session: Session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


@pytest.fixture
def ticket(db_session: Session, workspace: Workspace) -> Ticket:
    ticket = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-save-1",
        title="Save button",
        state=TicketState.DONE,
    )
    ticket.acceptance_criteria_json = json.dumps(CRITERIA)
    db_session.add(ticket)
    db_session.commit()
    return ticket


def _met(session: Session, ticket: Ticket, criterion: str) -> None:
    settle_met(
        session,
        ticket,
        criterion,
        tests=["tests/test_x.py::test_saves"],
        evidence_artifact_id=None,
        commit_sha="abc",
        settled_by="operator",
        reason="the test clicks save and reads the row back",
    )


def _person(session: Session, ticket: Ticket, criterion: str) -> None:
    settle_person(
        session,
        ticket,
        criterion,
        judges=PersonJudgment.LOOK,
        ask="Does the toast read well?",
        commit_sha="abc",
        settled_by="operator",
        reason="whether a sentence reads well is a judgment no capture can make",
    )


def _land(session: Session, ticket: Ticket, *, on_base: str = "") -> None:
    ticket.landed_sha = "f00d"
    ticket.landed_branch = "integration/lg-save-1"
    ticket.on_base_sha = on_base
    session.add(ticket)
    session.commit()


def test_done_state_with_unproven_criteria_and_no_landing_is_not_finished(
    db_session: Session, ticket: Ticket
):
    check = ticket_done_check(db_session, ticket)
    lines = done_check_lines(check)

    assert check.finished is False
    assert lines[0] == "Done check for lg-save-1: NOT finished."
    assert "- Delivery: not landed" in lines
    assert "- Criteria: 0 of 3 answered for (met 0, delegated 0)" in lines
    assert "  - no proof recorded: the button saves" in lines


def test_landed_but_not_on_main_is_not_finished_even_with_every_criterion_answered(
    db_session: Session, ticket: Ticket
):
    for criterion in CRITERIA[::2]:
        _met(db_session, ticket, criterion)
    _person(db_session, ticket, CRITERIA[1])
    _land(db_session, ticket)

    check = ticket_done_check(db_session, ticket)
    lines = done_check_lines(check)

    assert check.unproven == []
    assert check.finished is False
    assert any(
        line.startswith("- Delivery: landed on integration/lg-save-1, not on") for line in lines
    )
    assert (
        "- Criteria: 2 of 3 answered for (met 2, delegated 0); "
        "1 for the operator to judge at the gate"
    ) in lines


def test_on_main_with_every_criterion_answered_is_finished(db_session: Session, ticket: Ticket):
    for criterion in CRITERIA:
        _met(db_session, ticket, criterion)
    _land(db_session, ticket, on_base="0123456789abcdef")

    check = ticket_done_check(db_session, ticket)

    assert check.finished is True
    assert done_check_lines(check)[0] == "Done check for lg-save-1: FINISHED."
    assert "- Delivery: on main at 012345678" in done_check_lines(check)


def test_a_ticket_in_parts_is_finished_only_when_every_part_is_on_main(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    ticket.acceptance_criteria_json = "[]"
    db_session.add(ticket)
    parts = [
        make_ticket(
            db_session,
            workspace_id=workspace.id,
            external_id=f"lg-part-{n}",
            parent_ticket_id=ticket.id,
        )
        for n in range(NAMED + 2)
    ]
    parts[0].on_base_sha = "aaa"
    db_session.add(parts[0])
    db_session.commit()

    check = ticket_done_check(db_session, ticket)
    lines = done_check_lines(check)

    assert check.finished is False
    assert (
        "- Parts: 1 of 5 on main; not on main: lg-part-1, lg-part-2, lg-part-3 and 1 more" in lines
    )
    assert "- Criteria: none written" in lines


def test_the_drive_carries_the_check_and_the_authority_split():
    text = "\n".join(ticket_drive_blocks("lg-save-1", "Save button", ["Done check: NOT finished."]))

    assert "### Your job on this thread: finish lg-save-1 — Save button" in text
    assert "Done check: NOT finished." in text
    assert "Never end a turn on 'want me to…?'" in text
    assert "loregarden_register_chat_wait" in text
    assert "run the exact tests CI named" in text
    assert "LOREGARDEN_FULL_TESTS" not in text, "a push that asks for the full suite is refused"
    assert "loregarden_land_ticket on the tree's root" in text
    assert "force-push" in text.split("Ask first:")[1]
    assert "loregarden_enqueue_merge" in text.split("Ask first:")[0]


def test_the_triage_prompt_carries_the_drive(db_session: Session, ticket: Ticket):
    prompt = build_triage_prompt(ticket, [], "where is this?", session=db_session)

    assert "### Your job on this thread: finish lg-save-1 — Save button" in prompt
    assert "Done check for lg-save-1: NOT finished." in prompt


def test_the_criteria_route_reports_how_each_was_answered_for(
    client: TestClient, db_session: Session, ticket: Ticket
):
    _met(db_session, ticket, CRITERIA[0])
    _person(db_session, ticket, CRITERIA[1])

    body = client.get(f"/api/tickets/{ticket.id}/criteria").json()

    assert [(c["text"], c["disposition"]) for c in body["criteria"]] == [
        (CRITERIA[0], "met"),
        (CRITERIA[1], "person"),
        (CRITERIA[2], None),
    ]
    assert body["criteria"][1]["ask"] == "Does the toast read well?"
