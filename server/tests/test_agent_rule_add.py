"""Adding a rule from the ones that exist, and trying a check on past runs."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import StudioAgent, StudioAgentVersion
from loregarden.services.agent_rules.extract import RULES_HEADING, prompt_states, with_rule
from sqlmodel import Session, select
from tests.agent_rules_support import (
    RULES_PATH,
    bash_transcript,
    ended_run,
    own_rows,
    workspace,
)

PLANNER = RULES_PATH.format(slug="planner")
CHOICES = "/api/studio/agents/planner/rule-choices"
NEW = {
    "text": "Leave the lock files alone",
    "kind": "files",
    "patterns": ["*.lock"],
    "exceptions": [],
    "on_break": "send_back",
    "every_agent": False,
}
TRY = {key: value for key, value in NEW.items() if key != "text"}


@pytest.fixture(autouse=True)
def _stored_rules(client: TestClient):
    client.get("/api/studio/agents")


def _agent(session: Session, slug: str = "planner") -> StudioAgent:
    session.expire_all()
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


def _check(client: TestClient, session: Session, slug: str, **body) -> str:
    """Put a check on ``slug``'s first rule, keeping the rule's own words."""
    rule = own_rows(session, slug)[0]
    text = body.pop("text", rule.text)
    saved = client.put(
        f"{RULES_PATH.format(slug=slug)}/{rule.id}/check", json={**NEW, "text": text, **body}
    )
    assert saved.status_code == 200, saved.text
    return text


def _others(client: TestClient) -> list[dict]:
    return client.get(CHOICES).json()["on_other_agents"]


def test_a_prompt_rule_missing_from_the_tab_is_offered(client: TestClient, db_session: Session):
    agent = _agent(db_session)
    client.patch(
        "/api/studio/agents/planner",
        json={"role_body": f"{agent.role_body}\n- Never edit a generated file.\n"},
    )
    offered = client.get(CHOICES).json()["in_prompt"]
    assert [one["text"] for one in offered] == ["Never edit a generated file."]


def test_rules_on_other_agents_say_who_has_them_and_what_they_block(
    client: TestClient, db_session: Session
):
    text = _check(client, db_session, "verifier")
    first = _others(client)[0]
    assert (first["text"], first["agents"]) == (text, [_agent(db_session, "verifier").name])
    assert first["check"]["patterns"] == ["*.lock"]
    names = [agent for one in _others(client) for agent in one["agents"]]
    assert _agent(db_session).name not in names


def test_an_identical_check_is_listed_once_naming_every_agent_with_it(
    client: TestClient, db_session: Session
):
    _check(client, db_session, "verifier", text="Hands off locks")
    _check(client, db_session, "debugger", text="Do not touch lock files")
    _check(client, db_session, "spec", text="Locks are for uv", on_break="ask")
    checked = [one for one in _others(client) if one["check"]]
    assert [len(one["agents"]) for one in checked] == [2, 1]


def test_a_check_this_agent_already_has_is_not_offered_again(
    client: TestClient, db_session: Session
):
    _check(client, db_session, "verifier", text="Hands off locks")
    _check(client, db_session, "planner", text="Do not touch lock files")
    assert not [one for one in _others(client) if one["check"]]


def test_adding_a_rule_turns_it_on_and_writes_it_into_the_prompt(
    client: TestClient, db_session: Session
):
    before = _agent(db_session).version
    added = client.post(PLANNER, json=NEW)
    assert added.status_code == 200, added.text
    agent = _agent(db_session)
    assert added.json()["prompt_version"] == agent.version == before + 1
    assert agent.role_body.rstrip().endswith(f"{RULES_HEADING}\n\n- {NEW['text']}")
    version = db_session.exec(
        select(StudioAgentVersion)
        .where(StudioAgentVersion.agent_id == agent.id)
        .where(StudioAgentVersion.version == agent.version)
    ).one()
    assert NEW["text"] in version.change_note
    row = next(
        one
        for one in client.get(PLANNER).json()["own_rules"]
        if one["id"] == added.json()["rule"]["id"]
    )
    assert row["check"]["enabled"] and row["stopped_by"] == "Sent back to the agent"


def test_a_rule_the_prompt_states_leaves_the_prompt_alone(client: TestClient, db_session: Session):
    agent = _agent(db_session)
    client.patch(
        "/api/studio/agents/planner",
        json={"role_body": f"{agent.role_body}\n- Never edit a\n  **generated** file.\n"},
    )
    before = _agent(db_session)
    kept = (before.version, before.role_body)
    added = client.post(PLANNER, json={**NEW, "text": "Never edit a generated file."})
    assert added.json()["prompt_version"] is None
    after = _agent(db_session)
    assert (after.version, after.role_body) == kept


def test_an_added_rule_is_a_copy(client: TestClient, db_session: Session):
    text = _check(client, db_session, "verifier")
    added = client.post(PLANNER, json={**NEW, "text": text}).json()
    edited = client.put(
        f"{PLANNER}/{added['rule']['id']}/check",
        json={**NEW, "text": "Changed here", "patterns": ["other/"]},
    )
    assert edited.status_code == 200, edited.text
    theirs = next(
        one
        for one in client.get(RULES_PATH.format(slug="verifier")).json()["own_rules"]
        if one["text"] == text
    )
    assert theirs["check"]["patterns"] == ["*.lock"]


@pytest.mark.parametrize("scope", ["own", "every"])
def test_an_exact_duplicate_is_refused_and_names_the_rule(client: TestClient, scope, db_session):
    body = client.get(PLANNER).json()
    row = body["own_rules" if scope == "own" else "every_agent_rules"][0]
    version = _agent(db_session).version
    refused = client.post(PLANNER, json={**NEW, "text": f"  {row['text'].upper()} "})
    assert refused.status_code == 422
    assert refused.json()["detail"]["field"] == "text"
    assert refused.json()["detail"]["rule_id"] == row["id"]
    assert _agent(db_session).version == version


@pytest.mark.parametrize("body", [{"text": " "}, {"patterns": []}, {"patterns": ["/etc"]}])
def test_a_refused_rule_writes_nothing(client: TestClient, db_session: Session, body):
    before = (_agent(db_session).version, len(own_rows(db_session, "planner")))
    assert client.post(PLANNER, json={**NEW, **body}).status_code == 422
    assert (_agent(db_session).version, len(own_rows(db_session, "planner"))) == before


def test_an_unknown_agent_is_not_found(client: TestClient):
    path = RULES_PATH.format(slug="nobody")
    assert client.get("/api/studio/agents/nobody/rule-choices").status_code == 404
    assert client.post(path, json=NEW).status_code == 404
    assert client.post(f"{path}/try", json=TRY).status_code == 404


def test_trying_a_check_lists_the_runs_it_would_have_caught_and_saves_nothing(
    client: TestClient, db_session: Session
):
    ws = workspace(db_session)
    pushed = ended_run(
        db_session, ws.id, agent_id="planner", stdout=bash_transcript("git push origin x")
    )
    ended_run(db_session, ws.id, agent_id="planner", stdout=bash_transcript("git status"))
    ended_run(db_session, ws.id, agent_id="planner", stdout="")
    ended_run(db_session, ws.id, agent_id="verifier", stdout=bash_transcript("git push"))
    push = {**TRY, "kind": "commands", "patterns": ["git push"], "on_break": "refuse"}
    tried = client.post(f"{PLANNER}/try", json=push).json()
    assert [run["run_id"] for run in tried["runs"]] == [pushed.id]
    assert "git push origin x" in tried["runs"][0]["did"]
    # The run with no transcript was read, and could not be measured.
    assert (tried["measured_count"], tried["read_count"], tried["ended_count"]) == (2, 3, 3)
    every = client.post(f"{PLANNER}/try", json={**push, "every_agent": True}).json()
    assert (len(every["runs"]), every["measured_count"]) == (2, 3)
    assert not [one for one in client.get(PLANNER).json()["own_rules"] if one["check"]]


def test_a_caught_run_names_the_one_command_out_of_its_script(
    client: TestClient, db_session: Session
):
    ws = workspace(db_session)
    for script in (
        'cd /repo\ngit commit -m "a page of words"\ntimeout 9 git push -u origin x 2>&1 | tail -3',
        f"npm test && git push {'word ' * 90}",
    ):
        ended_run(db_session, ws.id, agent_id="planner", stdout=bash_transcript(script))
    push = {**TRY, "kind": "commands", "patterns": ["git push"], "on_break": "refuse"}
    did = sorted(run["did"] for run in client.post(f"{PLANNER}/try", json=push).json()["runs"])
    assert did[0].startswith("Ran git push -u origin x") and "tail" not in did[0]
    assert did[1].startswith("Ran git push word") and did[1].endswith("…") and len(did[1]) < 170


def test_trying_reads_the_newest_runs_and_says_how_many(
    client: TestClient, db_session: Session, monkeypatch
):
    from loregarden.services.agent_rules import try_check
    from tests.agent_rules_support import utc

    monkeypatch.setattr(try_check, "TRY_RUNS", 1)
    ws = workspace(db_session)
    for minutes, command in ((90, "git push"), (10, "git push --tags")):
        ended_run(
            db_session,
            ws.id,
            agent_id="planner",
            stdout=bash_transcript(command),
            started_at=utc(minutes),
            finished_at=utc(minutes - 5),
        )
    push = {**TRY, "kind": "commands", "patterns": ["git push"], "on_break": "refuse"}
    tried = client.post(f"{PLANNER}/try", json=push).json()
    assert [run["did"] for run in tried["runs"]] == ["Ran git push --tags"]
    assert (tried["read_count"], tried["ended_count"]) == (1, 2)


def test_a_check_that_cannot_be_measured_measures_nothing(client: TestClient):
    tried = client.post(f"{PLANNER}/try", json=TRY).json()
    assert (tried["runs"], tried["measured_count"]) == ([], 0)


def test_a_bad_check_is_refused_before_any_run_is_read(client: TestClient):
    refused = client.post(f"{PLANNER}/try", json={**TRY, "patterns": ["/etc"]})
    assert refused.status_code == 422 and refused.json()["detail"]["field"] == "patterns"


@pytest.mark.parametrize(
    ("prompt", "said"),
    [
        ("- Never push\n", True),
        ("Intro.\n\nNever push. Then report.\n", True),
        ("- never\n  `push`.\n", True),
        ("- Never push to main\n", False),
        ("- You may never push\n", False),
        ("", False),
    ],
)
def test_a_prompt_states_a_rule_only_in_full(prompt, said):
    assert prompt_states(prompt, "Never push") is said


def test_rules_added_later_join_the_first_under_one_heading():
    once = with_rule("# Role\n\nPlan it.\n", "One")
    twice = with_rule(once + "\n## After\n\nMore.\n", "Two")
    assert twice.count(RULES_HEADING) == 1
    assert "- One\n- Two\n\n## After\n\nMore.\n" in twice
    assert prompt_states(twice, "One") and prompt_states(twice, "Two")
