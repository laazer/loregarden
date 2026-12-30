"""Agent Studio's Skills tab: what differs from its file, what a prompt leaves out, and use."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    Skill,
    StudioAgent,
    Ticket,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.doctor_live_prompts import drifted_prompts
from loregarden.services.skill_service import parse_skill_markdown
from loregarden.skills.registry import SKILL_PROMPT_CAP, skill_prompt_block
from sqlmodel import Session, select

SLUG = "fix-churn"
FILE = f"skills/{SLUG}/SKILL.md"
URL = f"/api/studio/skills/{SLUG}"


def _file():
    text = (settings.seed_context_dir / FILE).read_text(encoding="utf-8")
    return parse_skill_markdown(SLUG, text)


def _skill(session: Session) -> Skill:
    session.expire_all()
    return session.exec(select(Skill).where(Skill.slug == SLUG)).one()


def _set_live(session: Session, body: str) -> None:
    skill = _skill(session)
    skill.body = body
    session.add(skill)
    session.commit()


def _edit(client: TestClient, body: str, note: str = "mine") -> dict:
    live = client.get(URL).json()
    named = {"name": live["name"], "description": live["description"]}
    res = client.patch(URL, json={**named, "body": body, "change_note": note})
    assert res.status_code == 200, res.text
    return res.json()


def _listed(client: TestClient) -> dict:
    return next(s for s in client.get("/api/studio/skills").json() if s["slug"] == SLUG)


def test_a_skill_says_whether_it_matches_its_file_and_who_made_it_differ(client, db_session):
    listed = _listed(client)
    assert (listed["role_file"], listed["role_file_state"]) == (FILE, "matches")
    _set_live(db_session, "As its file read before.")
    assert _listed(client)["role_file_state"] == "out_of_date"
    assert _edit(client, "Mine.")["role_file_state"] == "edited"
    # The doctor and Studio answer from one rule.
    drifted = {p.name: p.owners for p in drifted_prompts(db_session)}
    assert drifted[f"skill {SLUG}"] == ("studio-ui",)


def test_a_skill_with_no_file_has_nothing_to_compare(client):
    client.post("/api/studio/skills", json={"slug": "mine", "body": "x"})
    body = client.get("/api/studio/skills/mine").json()
    assert (body["role_file"], body["role_file_state"]) == ("", "no_file")
    assert client.get("/api/studio/skills/mine/file").status_code == 404


def test_an_unreadable_file_is_an_error_and_never_a_match(
    client, db_session, monkeypatch, tmp_path
):
    (tmp_path / "skills" / SLUG).mkdir(parents=True)
    (tmp_path / FILE).write_bytes(b"\xff\xfe\xfa")
    monkeypatch.setattr(settings, "seed_context_dir", tmp_path)
    assert client.get(URL).json()["role_file_state"] == "unreadable"
    assert client.get(f"{URL}/file").status_code == 500


@pytest.mark.parametrize("length", [SKILL_PROMPT_CAP, SKILL_PROMPT_CAP + 1])
def test_the_cut_is_the_one_a_prompt_makes(client, db_session, length):
    # Not ASCII, so a count in bytes or UTF-16 units would come out different.
    text = "🌱" * length
    _set_live(db_session, text)
    listed = _listed(client)
    parts = client.get(f"{URL}/prompt").json()
    assert (listed["prompt_length"], listed["prompt_cap"]) == (length, SKILL_PROMPT_CAP)
    assert parts == {"kept": text[:SKILL_PROMPT_CAP], "cut": text[SKILL_PROMPT_CAP:]}
    assert skill_prompt_block(SLUG, text)[-1] == parts["kept"]


def test_length_is_counted_with_placeholders_filled_in(client, db_session):
    _set_live(db_session, "The cap is {{lg:threshold:SKILL_PROMPT_CAP}} characters.")
    parts = client.get(f"{URL}/prompt").json()
    assert parts["kept"] == f"The cap is {SKILL_PROMPT_CAP} characters."
    assert _listed(client)["prompt_length"] == len(parts["kept"])


def test_the_comparison_says_how_much_of_the_file_a_prompt_would_leave_out(
    client, db_session, monkeypatch
):
    _set_live(db_session, "Mine.")
    monkeypatch.setattr("loregarden.services.studio_skill_file.SKILL_PROMPT_CAP", 100)
    body = client.get(f"{URL}/file").json()
    assert body == {
        "role_file": FILE,
        "state": "out_of_date",
        "live_text": "Mine.",
        "file_text": _file().body,
        "file_cut": len(_file().body) - 100,
    }


def test_using_the_file_replaces_the_skill_and_updates_resume(client, db_session):
    client.patch(URL, json={"name": "X", "description": "Y", "body": "Mine.", "change_note": "m"})
    before = _skill(db_session).version

    res = client.post(f"{URL}/file/use")

    assert res.status_code == 200, res.text
    assert res.json()["role_file_state"] == "matches"
    skill = _skill(db_session)
    parsed = _file()
    assert (skill.body, skill.name, skill.description, skill.version) == (
        parsed.body,
        parsed.name,
        parsed.description,
        before + 1,
    )
    newest = client.get(f"{URL}/versions").json()[0]
    assert newest["change_note"] == f"Replaced with agent_context/{FILE}"
    # Nothing to replace, so no version.
    client.post(f"{URL}/file/use")
    assert _skill(db_session).version == before + 1


def test_each_version_says_who_saved_it_and_what_it_changed(client, db_session):
    body = _skill(db_session).body
    _edit(client, "Mine.", "shorter")
    client.patch(URL, json={"name": "New", "description": "d", "body": "Mine.", "change_note": ""})
    versions = client.get(f"{URL}/versions").json()
    assert [(v["version"], v["change"], v["by_person"]) for v in versions] == [
        (3, "settings", True),
        (2, "prompt", True),
        (1, "first", False),
    ]
    assert versions[0]["changed_settings"] == ["name", "description"]
    one = client.get(f"{URL}/versions/2").json()
    assert (one["prompt_before"], one["prompt"]) == (body, "Mine.")


def test_restoring_goes_back_as_a_new_version(client, db_session):
    body = _skill(db_session).body
    _edit(client, "Mine.")
    res = client.post(f"{URL}/versions/1/restore", json={"change_note": "Restored from v1"})
    assert (res.json()["body"], res.json()["version"]) == (body, 3)
    assert res.json()["role_file_state"] == "matches"


def _run(session: Session, skill: str, status: RunStatus) -> None:
    ticket = session.exec(select(Ticket)).first()
    workspace = session.exec(select(Workspace)).first()
    assert ticket and workspace
    session.add(
        AgentRun(
            run_code=f"run_{uuid4().hex[:8]}",
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            agent_id="planner",
            skill_name=skill,
            stage_key="plan",
            status=status,
        )
    )
    session.commit()


def test_usage_counts_finished_runs_and_names_every_stage_that_runs_it(client, db_session):
    for status in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.RUNNING):
        _run(db_session, SLUG, status)
    agent = db_session.exec(select(StudioAgent).where(StudioAgent.slug == "verifier")).one()
    agent.default_skill = SLUG
    db_session.add(agent)
    template = db_session.exec(select(WorkflowTemplate)).first()
    template.stages_json = json.dumps(
        [
            {"key": "own", "name": "Own", "agent_id": "spec", "skill_name": SLUG},
            {
                "key": "lanes",
                "name": "Lanes",
                "stage_type": "parallel",
                "skill_name": SLUG,
                "parallel_agents": [
                    {"agent_id": "planner"},
                    {"agent_id": "spec", "skill_name": "plan"},
                ],
            },
            {"key": "fallback", "name": "Fallback", "agent_id": "verifier"},
        ]
    )
    db_session.add(template)
    db_session.commit()

    usage = {u["slug"]: u for u in client.get("/api/studio/skill-usage").json()}

    assert usage[SLUG]["runs"] == 2
    assert usage[SLUG]["last_run_at"]
    here = [u for u in usage[SLUG]["uses"] if u["workflow"] == template.slug]
    assert [(u["stage"], u["agent_id"]) for u in here] == [
        ("own", "spec"),
        ("lanes", "planner"),
        ("fallback", "verifier"),
    ]
    assert usage["vulcan"]["runs"] == 0 and usage["vulcan"]["last_run_at"] is None
