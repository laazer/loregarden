"""Baxter's choice questions: posted as a `qa` card with options, answered once by click.

Both triage chats are covered — Home Baxter (`baxter_chat_messages`) and ticket
triage (`triage_messages`) — because each has its own send path and each must
refuse the second answer to the same card.
"""

import json

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain.chat_primitives import QAPart
from loregarden.services.chat_primitives.parser import parse_reply

QUESTION_REPLY = (
    "The gate run is stuck behind a dead lease.\n\n"
    "```loregarden\n"
    + json.dumps(
        {
            "primitive": "qa",
            "title": "How should I unstick it?",
            "items": [
                {
                    "id": "next",
                    "question": "What should I do with the stuck run?",
                    "options": [
                        {"label": "Restart", "description": "Re-run the stage from scratch"},
                        {"label": "Skip"},
                        {"label": "Wait"},
                    ],
                    "allow_other": True,
                }
            ],
        }
    )
    + "\n```"
)

ANSWER = "1. What should I do with the stuck run?\nAnswer: Restart"


def _fence(item: dict) -> str:
    return "```loregarden\n" + json.dumps({"primitive": "qa", "items": [item]}) + "\n```"


# ── Posting ──────────────────────────────────────────────────────────────────


def test_a_question_with_options_parses_into_a_choice_card():
    parsed = parse_reply(QUESTION_REPLY)

    assert parsed.rejected == []
    card = QAPart.model_validate(parsed.parts[-1].model_dump())
    item = card.items[0]
    assert [option.label for option in item.options] == ["Restart", "Skip", "Wait"]
    assert item.options[0].description == "Re-run the stage from scratch"
    assert item.allow_other is True


def test_a_question_without_options_is_still_free_text():
    parsed = parse_reply(_fence({"id": "q", "question": "Why?"}))

    item = QAPart.model_validate(parsed.parts[0].model_dump()).items[0]
    assert item.options == []
    assert item.allow_other is False


@pytest.mark.parametrize(
    "options",
    [
        pytest.param([{"label": "Only one"}], id="one-option-is-no-choice"),
        pytest.param([{"label": f"o{n}"} for n in range(5)], id="five-is-too-many"),
        pytest.param([{"label": "Same"}, {"label": "Same"}], id="duplicate-labels"),
        pytest.param([{"label": "Fine"}, {"label": "  "}], id="blank-label"),
    ],
)
def test_a_malformed_choice_stays_visible_text(options: list[dict]):
    parsed = parse_reply(_fence({"id": "q", "question": "Which?", "options": options}))

    assert [fence.kind for fence in parsed.rejected] == ["qa"]
    assert all(part.primitive != "qa" for part in parsed.parts)


# ── Home Baxter ──────────────────────────────────────────────────────────────

_HOME = "/api/workspaces/loregarden/baxter-chat/sessions"


def _home_thread(client: TestClient, monkeypatch) -> tuple[str, dict]:
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", QUESTION_REPLY)
    session_id = client.post(_HOME, json={}).json()["id"]
    res = client.post(f"{_HOME}/{session_id}/messages", json={"content": "Why is 812 stuck?"})
    assert res.status_code == 202
    card = client.get(f"{_HOME}/{session_id}").json()["messages"][-1]
    return session_id, card


def test_home_posts_the_choice_card_with_its_options(client: TestClient, monkeypatch):
    _, card = _home_thread(client, monkeypatch)

    qa = next(part for part in card["parts"] if part["primitive"] == "qa")
    assert [option["label"] for option in qa["items"][0]["options"]] == [
        "Restart",
        "Skip",
        "Wait",
    ]
    assert qa["items"][0]["allow_other"] is True


def test_home_answer_lands_in_the_thread_and_the_agent_continues(client: TestClient, monkeypatch):
    session_id, card = _home_thread(client, monkeypatch)
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "Restarting the stage now.")

    res = client.post(
        f"{_HOME}/{session_id}/messages",
        json={"content": ANSWER, "answers_question": card["id"]},
    )

    assert res.status_code == 202
    messages = client.get(f"{_HOME}/{session_id}").json()["messages"]
    assert [(m["role"], m["content"]) for m in messages[-2:]] == [
        ("user", ANSWER),
        ("assistant", "Restarting the stage now."),
    ]


def test_home_second_answer_to_the_same_card_is_refused(client: TestClient, monkeypatch):
    session_id, card = _home_thread(client, monkeypatch)
    first = client.post(
        f"{_HOME}/{session_id}/messages",
        json={"content": ANSWER, "answers_question": card["id"]},
    )
    assert first.status_code == 202
    count = len(client.get(f"{_HOME}/{session_id}").json()["messages"])

    second = client.post(
        f"{_HOME}/{session_id}/messages",
        json={
            "content": "1. What should I do with the stuck run?\nAnswer: Skip",
            "answers_question": card["id"],
        },
    )

    assert second.status_code == 409
    assert "already answered" in second.json()["detail"]
    assert len(client.get(f"{_HOME}/{session_id}").json()["messages"]) == count


def test_home_answer_naming_a_message_that_asks_nothing_is_refused(client: TestClient, monkeypatch):
    session_id, _ = _home_thread(client, monkeypatch)
    user_turn = client.get(f"{_HOME}/{session_id}").json()["messages"][0]

    res = client.post(
        f"{_HOME}/{session_id}/messages",
        json={"content": ANSWER, "answers_question": user_turn["id"]},
    )

    assert res.status_code == 400


def test_home_answer_cannot_reach_a_card_in_another_conversation(client: TestClient, monkeypatch):
    _, card = _home_thread(client, monkeypatch)
    other = client.post(_HOME, json={}).json()["id"]

    res = client.post(
        f"{_HOME}/{other}/messages",
        json={"content": ANSWER, "answers_question": card["id"]},
    )

    assert res.status_code == 400


# ── Ticket triage ────────────────────────────────────────────────────────────


def _triage_thread(client: TestClient, monkeypatch) -> tuple[str, dict]:
    monkeypatch.setenv("LOREGARDEN_TRIAGE_STUB_RESPONSE", QUESTION_REPLY)
    ticket_id = client.get("/api/tickets").json()[0]["id"]
    res = client.post(
        f"/api/tickets/{ticket_id}/triage/messages", json={"content": "Why is it stuck?"}
    )
    assert res.status_code == 202
    card = client.get(f"/api/tickets/{ticket_id}/triage").json()["messages"][-1]
    assert any(part["primitive"] == "qa" for part in card["parts"])
    return ticket_id, card


def test_triage_answer_lands_and_a_second_one_is_refused(client: TestClient, monkeypatch):
    ticket_id, card = _triage_thread(client, monkeypatch)
    monkeypatch.setenv("LOREGARDEN_TRIAGE_STUB_RESPONSE", "Restarting the stage now.")

    first = client.post(
        f"/api/tickets/{ticket_id}/triage/messages",
        json={"content": ANSWER, "answers_question": card["id"]},
    )
    assert first.status_code == 202
    messages = client.get(f"/api/tickets/{ticket_id}/triage").json()["messages"]
    assert [(m["role"], m["content"]) for m in messages[-2:]] == [
        ("user", ANSWER),
        ("assistant", "Restarting the stage now."),
    ]

    second = client.post(
        f"/api/tickets/{ticket_id}/triage/messages",
        json={"content": ANSWER, "answers_question": card["id"]},
    )
    assert second.status_code == 409
    after = client.get(f"/api/tickets/{ticket_id}/triage").json()["messages"]
    assert len(after) == len(messages)


def test_triage_answer_naming_another_tickets_card_is_refused(client: TestClient, monkeypatch):
    _, card = _triage_thread(client, monkeypatch)
    other_ticket = client.get("/api/tickets").json()[1]["id"]

    res = client.post(
        f"/api/tickets/{other_ticket}/triage/messages",
        json={"content": ANSWER, "answers_question": card["id"]},
    )

    assert res.status_code == 400
