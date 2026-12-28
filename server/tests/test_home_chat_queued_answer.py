"""The question card's answer, sent while a turn runs, through each surface's API.

`test_chat_busy_send_conformance` drives the queue itself on every surface;
this is what the card sends (`queue_if_busy`) and what it gets back: kept and
shown queued, the composer's plain send still refused, and a second answer to
the same card refused while the first still waits.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import (
    BaxterChatMessage,
    BaxterChatSession,
    ChatSurface,
    Ticket,
    TriageMessage,
    Workspace,
)
from loregarden.services import baxter_chat_run_service, triage_run_service
from loregarden.services.chat_queue import queued_for
from loregarden.services.chat_wait import thread_key
from sqlmodel import Session
from tests.factories import make_workspace_ticket
from tests.test_chat_wait import BRANCH, _running_branch, _running_home, _running_triage

QUESTION = (
    "```loregarden\n"
    '{"primitive":"qa","title":"Raise max_parallel?","items":[{"id":"n","question":"To what?",'
    '"options":[{"label":"3"},{"label":"1"}]}]}\n'
    "```"
)


@pytest.fixture
def ticket(db_session: Session) -> Ticket:
    return make_workspace_ticket(db_session, "queued-answer")


@pytest.fixture
def workspace(db_session: Session, ticket: Ticket) -> Workspace:
    found = db_session.get(Workspace, ticket.workspace_id)
    assert found is not None
    return found


@pytest.fixture
def chat(db_session: Session, workspace: Workspace) -> BaxterChatSession:
    thread = BaxterChatSession(workspace_id=workspace.id, title="queued answer")
    db_session.add(thread)
    db_session.commit()
    db_session.refresh(thread)
    return thread


@pytest.fixture(autouse=True)
def nothing_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOREGARDEN_SYNC_RUNS", raising=False)
    monkeypatch.setattr(baxter_chat_run_service, "schedule_baxter_chat_turn", lambda _id: None)
    monkeypatch.setattr(triage_run_service, "schedule_triage_turn", lambda _id: None)


def test_home_keeps_the_cards_answer_and_still_refuses_the_composer(
    client: TestClient, db_session, workspace, chat
):
    _running_home(db_session, workspace, chat)
    url = f"/api/workspaces/{workspace.slug}/baxter-chat/sessions/{chat.id}/messages"

    response = client.post(url, json={"content": "Keep it at 1", "queue_if_busy": True})

    assert response.status_code == 202, response.text
    shown = [m for m in response.json()["messages"] if m["role"] == "user"]
    assert [(m["content"], m.get("queued")) for m in shown] == [("Keep it at 1", True)]
    assert client.post(url, json={"content": "and another"}).status_code == 409


def test_home_refuses_a_second_answer_to_a_card_while_the_first_waits(
    client: TestClient, db_session, workspace, chat
):
    card = BaxterChatMessage(session_id=chat.id, role="assistant", content=QUESTION)
    db_session.add(card)
    db_session.commit()
    _running_home(db_session, workspace, chat)
    url = f"/api/workspaces/{workspace.slug}/baxter-chat/sessions/{chat.id}/messages"
    answer = {"queue_if_busy": True, "answers_question": card.id}

    first = client.post(url, json={**answer, "content": "1"})
    second = client.post(url, json={**answer, "content": "3"})

    assert first.status_code == 202, first.text
    assert second.status_code == 409
    assert [r.content for r in queued_for(db_session, ChatSurface.HOME, chat.id)] == ["1"]


def test_ticket_triage_keeps_the_cards_answer_and_refuses_a_second(
    client: TestClient, db_session, ticket
):
    card = TriageMessage(ticket_id=ticket.id, role="assistant", content=QUESTION)
    db_session.add(card)
    db_session.commit()
    _running_triage(db_session, ticket)
    url = f"/api/tickets/{ticket.id}/triage/messages"
    answer = {"queue_if_busy": True, "answers_question": card.id}

    first = client.post(url, json={**answer, "content": "1"})
    second = client.post(url, json={**answer, "content": "3"})

    assert first.status_code == 202, first.text
    assert first.json()["user_message"]["queued"] is True
    assert second.status_code == 409
    snapshot = client.get(f"/api/tickets/{ticket.id}/triage").json()
    assert [m["content"] for m in snapshot["messages"] if m.get("queued")] == ["1"]
    assert client.post(url, json={"content": "plain"}).status_code == 409


def test_branch_triage_keeps_the_cards_answer(client: TestClient, db_session, workspace):
    _running_branch(db_session, workspace)
    url = f"/api/workspaces/{workspace.slug}/branch-triage/chat/messages?branch={BRANCH}"

    kept = client.post(url, json={"content": "1", "queue_if_busy": True})

    assert kept.status_code == 202, kept.text
    assert kept.json()["user_message"]["queued"] is True
    key = thread_key(ChatSurface.BRANCH_TRIAGE, workspace_slug=workspace.slug, branch=BRANCH)
    assert [r.content for r in queued_for(db_session, ChatSurface.BRANCH_TRIAGE, key)] == ["1"]
    snapshot = client.get(
        f"/api/workspaces/{workspace.slug}/branch-triage/chat?branch={BRANCH}"
    ).json()
    assert [m["content"] for m in snapshot["messages"] if m.get("queued")] == ["1"]
    assert client.post(url, json={"content": "plain"}).status_code == 409
