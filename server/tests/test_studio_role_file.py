"""Agent Studio says when a live prompt differs from its file, and what each version changed."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from loregarden.agents.registry import AGENTS
from loregarden.config import settings
from loregarden.db.migrations_role_refresh import role_editors
from loregarden.models.domain import StudioAgent, StudioAgentVersion
from loregarden.services.doctor_live_prompts import drifted_prompts
from loregarden.services.studio_agent_config import ensure_studio_role_preamble
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body

SLUG = "gatekeeper"
ROLE_FILE = str(AGENTS[SLUG]["role_file"])
URL = f"/api/studio/agents/{SLUG}"


def _agent(session: Session) -> StudioAgent:
    session.expire_all()
    return session.exec(select(StudioAgent).where(StudioAgent.slug == SLUG)).one()


def _set_live(session: Session, body: str) -> None:
    agent = _agent(session)
    agent.role_body = body
    session.add(agent)
    session.commit()


def _edit(client: TestClient, body: str, note: str = "mine") -> None:
    res = client.patch(URL, json={"role_body": body, "change_note": note})
    assert res.status_code == 200, res.text


def _save_version(session: Session, version: int, by: str, **changes) -> None:
    """A version like the one before it but for `changes`; a None value leaves the key out."""
    agent = _agent(session)
    last = session.exec(
        select(StudioAgentVersion)
        .where(StudioAgentVersion.agent_id == agent.id)
        .order_by(StudioAgentVersion.version.desc())
    ).first()
    snapshot = {"role_body": agent.role_body, **json.loads(last.snapshot_json), **changes}
    session.add(
        StudioAgentVersion(
            id=str(uuid4()),
            agent_id=agent.id,
            version=version,
            created_by=by,
            snapshot_json=json.dumps({k: v for k, v in snapshot.items() if v is not None}),
        )
    )
    session.commit()


def _listed(client: TestClient) -> dict:
    return next(a for a in client.get("/api/studio/agents").json() if a["slug"] == SLUG)


def test_a_prompt_that_matches_its_file_says_so(client):
    listed = _listed(client)
    assert (listed["role_file"], listed["role_file_state"]) == (ROLE_FILE, "matches")


def test_nobody_s_difference_is_out_of_date_and_a_person_s_is_edited(client, db_session):
    _set_live(db_session, "The role as its file read before. memory_protocol_v1.md")
    assert _listed(client)["role_file_state"] == "out_of_date"
    _edit(client, "Mine. memory_protocol_v1.md")
    assert _listed(client)["role_file_state"] == "edited"
    # The doctor and Studio answer from one rule.
    drifted = {p.name: p.owners for p in drifted_prompts(db_session)}
    assert drifted[f"agent {SLUG}"] == ("studio-ui",)


def test_an_agent_made_in_studio_has_no_file(client):
    client.post("/api/studio/agents", json={"slug": "mine", "name": "Mine", "role_body": "x"})
    body = client.get("/api/studio/agents/mine").json()
    assert (body["role_file"], body["role_file_state"]) == ("", "no_file")
    res = client.get("/api/studio/agents/mine/role-file")
    assert res.status_code == 404
    assert "made in Studio" in res.json()["detail"]


def test_the_comparison_is_the_stored_text_on_both_sides(client, db_session):
    # No preamble marker: Studio's editor would show this with the preamble added,
    # which the agent's file does not have and the row does not either.
    _set_live(db_session, "Bare role.")
    body = client.get(f"{URL}/role-file").json()
    assert body == {
        "role_file": ROLE_FILE,
        "state": "out_of_date",
        "live_text": "Bare role.",
        "file_text": seed_body(ROLE_FILE),
    }


def test_an_unreadable_file_is_an_error_and_never_a_match(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "seed_context_dir", tmp_path)
    assert _listed(client)["role_file_state"] == "unreadable"
    for res in (client.get(f"{URL}/role-file"), client.post(f"{URL}/role-file/use")):
        assert res.status_code == 500
        assert ROLE_FILE in res.json()["detail"]
    assert _agent(db_session).role_body


def test_using_the_file_replaces_the_prompt_and_updates_resume(client, db_session):
    _edit(client, "Mine. memory_protocol_v1.md")
    before = _agent(db_session).version

    res = client.post(f"{URL}/role-file/use")

    assert res.status_code == 200
    assert (res.json()["role_file_state"], res.json()["version"]) == ("matches", before + 1)
    agent = _agent(db_session)
    assert agent.role_body == seed_body(ROLE_FILE)
    assert role_editors(db_session.connection(), agent.id) == set()
    newest = client.get(f"{URL}/versions").json()[0]
    assert (newest["change"], newest["by_person"]) == ("prompt", True)
    assert ROLE_FILE in newest["change_note"]


def test_using_the_file_when_it_already_matches_saves_nothing(client, db_session):
    before = _agent(db_session).version
    assert client.post(f"{URL}/role-file/use").status_code == 200
    assert _agent(db_session).version == before


def test_every_role_file_survives_a_save_unchanged():
    """The save dialog compares the draft with the file: a file the save would add a
    preamble to could never be reached by pasting it in."""
    for cfg in AGENTS.values():
        if cfg.get("role_file"):
            text = seed_body(str(cfg["role_file"]))
            assert ensure_studio_role_preamble(text) == text.strip(), cfg["role_file"]


def test_each_version_says_what_it_changed(client, db_session):
    tools = json.loads(_agent(db_session).mcp_tools_json)
    more = json.dumps([*tools, "loregarden_new"])
    _save_version(db_session, 2, "reconcile", mcp_tools_json=more)
    _save_version(db_session, 3, "migration", role_body="From the file.")
    _save_version(db_session, 4, "studio-ui", timeout=1234)
    # A person narrowing the tools is their decision, not an automatic update.
    _save_version(db_session, 5, "studio-ui", mcp_tools_json=json.dumps(tools))
    # A column that did not exist when the last version was saved has not changed.
    _save_version(db_session, 6, "studio-ui", role_body="By hand.", tool_grants_json=None)
    _save_version(db_session, 7, "reconcile", mcp_tools_json=more, tool_grants_json="{}")

    rows = client.get(f"{URL}/versions").json()

    seen = [
        (r["version"], r["change"], r["by_person"], r["changed_settings"], r["added_tools"])
        for r in rows
    ]
    assert seen == [
        (7, "tools", False, ["mcp_tools_json"], ["loregarden_new"]),
        (6, "prompt", True, [], []),
        (5, "settings", True, ["mcp_tools_json"], []),
        (4, "settings", True, ["timeout"], []),
        (3, "prompt", False, [], []),
        (2, "tools", False, ["mcp_tools_json"], ["loregarden_new"]),
        (1, "first", False, [], []),
    ]


def test_a_version_carries_its_prompt_and_the_one_before(client, db_session):
    first = _agent(db_session).role_body
    _save_version(db_session, 2, "migration", role_body=None)
    _save_version(db_session, 3, "studio-ui", role_body="By hand.")

    lost = client.get(f"{URL}/versions/2").json()
    # Said to have changed the prompt, because only a refresh saved one without it.
    assert (lost["change"], lost["prompt"], lost["prompt_before"]) == ("prompt", None, first)
    kept = client.get(f"{URL}/versions/3").json()
    assert (kept["prompt"], kept["prompt_before"]) == ("By hand.", first)
    assert client.get(f"{URL}/versions/99").status_code == 404


@pytest.mark.parametrize("path", ["role-file", "versions"])
def test_an_agent_that_does_not_exist_is_404(client, path):
    assert client.get(f"/api/studio/agents/nobody/{path}").status_code == 404


def test_a_save_from_studio_does_not_claim_a_setting_it_left_alone(client):
    """Studio sends every field back, and a row's `{}` grants return written out in full."""
    grants = _listed(client)["tool_grants"]
    body = {"role_body": "Mine. memory_protocol_v1.md", "tool_grants": grants}
    assert client.patch(URL, json=body).status_code == 200
    assert client.get(f"{URL}/versions").json()[0]["changed_settings"] == []

    assert client.patch(URL, json={"tool_grants": {"posture": "allowlist"}}).status_code == 200
    assert client.get(f"{URL}/versions").json()[0]["changed_settings"] == ["tool_grants_json"]
