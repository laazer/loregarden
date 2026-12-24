"""Composer `/` commands: `/skill` on a chat turn."""

from fastapi.testclient import TestClient
from loregarden.models.domain import Workspace
from loregarden.services.baxter_chat_service import build_baxter_chat_prompt
from loregarden.skills.registry import list_skills
from sqlmodel import Session, select


def _new_chat(client: TestClient) -> str:
    res = client.post("/api/workspaces/loregarden/baxter-chat/sessions", json={})
    assert res.status_code == 201
    return res.json()["id"]


def test_chat_turn_records_the_chosen_skill(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "ok")
    skill = list_skills()[0]
    chat_id = _new_chat(client)

    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{chat_id}/messages",
        json={"content": "review the diff", "skill": skill},
    )
    assert res.status_code == 202

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{chat_id}").json()
    assert snapshot["messages"][0]["skill_name"] == skill
    # The assistant turn is what the choice produced, not where it is recorded.
    assert snapshot["messages"][1]["skill_name"] == ""


def test_unknown_skill_is_rejected_rather_than_ignored(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "ok")
    chat_id = _new_chat(client)

    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{chat_id}/messages",
        json={"content": "hello", "skill": "not-a-real-skill"},
    )
    assert res.status_code == 400
    assert "not-a-real-skill" in res.json()["detail"]


def test_chosen_skill_body_reaches_the_prompt(client: TestClient, db_session: Session):
    skill = list_skills()[0]
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()

    prompt = build_baxter_chat_prompt(
        workspace=workspace,
        history=[],
        latest_user_message="review the diff",
        approvals=[],
        tickets=[],
        skill_name=skill,
    )
    assert "## Skill" in prompt

    without = build_baxter_chat_prompt(
        workspace=workspace,
        history=[],
        latest_user_message="review the diff",
        approvals=[],
        tickets=[],
    )
    assert "## Skill" not in without
