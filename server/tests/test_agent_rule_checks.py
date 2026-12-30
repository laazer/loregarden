"""An operator's check on a rule: what may be saved, what it covers, and what a run is given."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from loregarden.agents.rule_command_guard import RULE_CHECKS_ENV
from loregarden.db.versions.agent_rule_checks import m_agent_rule_checks
from loregarden.models.domain import StudioAgent
from loregarden.models.domain.agent_rules_tables import (
    AgentRule,
    AgentRuleCheck,
    AgentRunRuleChecks,
    RuleBreakAction,
    RuleCheckKind,
)
from loregarden.services.agent_rules.check_match import broken_by
from loregarden.services.agent_rules.check_spec import (
    CheckSpec,
    RuleCheckInvalid,
    checked_spec,
    forbidden,
)
from loregarden.services.agent_rules.checks import (
    checks_on,
    command_check_env,
    give_checks,
    given_checks,
)
from sqlalchemy import inspect, text
from sqlmodel import Session, select
from tests.agent_rules_support import (
    RULES_PATH,
    bash_transcript,
    ended_run,
    own_rows,
    record_tool_call,
    workspace,
)

CHECK_PATH = RULES_PATH + "/{rule_id}/check"
FILES = {
    "text": "Leave the lock files alone",
    "kind": "files",
    "patterns": ["*.lock"],
    "exceptions": [],
    "on_break": "send_back",
    "every_agent": False,
}
COMMANDS = {**FILES, "kind": "commands", "patterns": ["git push"], "on_break": "refuse"}


def _spec(*patterns: str, exceptions: tuple[str, ...] = ()) -> CheckSpec:
    return checked_spec(
        RuleCheckKind.FILES, list(patterns), list(exceptions), RuleBreakAction.SEND_BACK
    )


@pytest.mark.parametrize(
    ("pattern", "path", "covered"),
    [
        ("client/src/test", "client/src/test/a/b.json", True),
        ("client/src/test/", "client/src/test/a.json", True),
        ("client/src/test", "client/src/tests.ts", False),
        ("*.lock", "server/uv.lock", True),
        ("node_modules", "client/node_modules/a/b.js", True),
        ("client/**/*.css", "client/src/a/b.css", True),
        ("client/*.css", "client/src/b.css", False),
        ("./README.md", "README.md", True),
        ("*.{png,svg}", "docs/a.svg", True),
    ],
)
def test_which_paths_a_pattern_covers(pattern, path, covered):
    assert forbidden(_spec(pattern), [path]) == ([path] if covered else [])


def test_an_exception_wins_over_the_pattern():
    spec = _spec("docs/", exceptions=("docs/mine/",))
    assert forbidden(spec, ["docs/a.md", "docs/mine/a.md"]) == ["docs/a.md"]


@pytest.mark.parametrize(
    ("kind", "patterns", "exceptions", "on_break", "field"),
    [
        ("files", ["", "  "], [], "send_back", "patterns"),
        ("files", ["/etc/passwd"], [], "send_back", "patterns"),
        ("files", ["../other"], [], "send_back", "patterns"),
        ("files", ["a"], ["~/b"], "send_back", "exceptions"),
        ("files", ["a"], [], "refuse", "on_break"),
        ("commands", [], [], "refuse", "patterns"),
        ("commands", ["a && b"], [], "refuse", "patterns"),
        ("commands", ["git push"], [], "send_back", "on_break"),
        ("required_tool", ["no_such_tool"], [], "send_back", "patterns"),
    ],
)
def test_a_check_that_could_not_hold_is_refused_and_names_its_field(
    kind, patterns, exceptions, on_break, field
):
    with pytest.raises(RuleCheckInvalid) as refused:
        checked_spec(RuleCheckKind(kind), patterns, exceptions, RuleBreakAction(on_break))
    assert refused.value.payload["field"] == field


@pytest.fixture(name="rules")
def rules_fixture(client: TestClient, db_session: Session):
    """The planner's stored rules, filled the way opening Studio fills them."""
    client.get("/api/studio/agents")
    return own_rows(db_session, "planner")


def _put(client: TestClient, rule_id: str, slug: str = "planner", **body):
    return client.put(CHECK_PATH.format(slug=slug, rule_id=rule_id), json={**FILES, **body})


def _view(client: TestClient, slug: str = "planner") -> dict:
    return client.get(RULES_PATH.format(slug=slug)).json()


def _row(body: dict, rule_id: str, group: str = "own_rules") -> dict:
    return next(row for row in body[group] if row["id"] == rule_id)


def test_landing_it_turns_no_check_on(db_session: Session, rules):
    assert rules
    assert db_session.exec(select(AgentRuleCheck)).all() == []


def test_a_check_is_turned_on_edited_and_turned_off(client: TestClient, rules):
    rule_id = rules[0].id
    on = _put(client, rule_id)
    assert on.status_code == 200, on.text
    row = on.json()
    assert row["id"] == rule_id
    # Its runs are counted when the tab is read, not while a save is waited for.
    assert row["broken_label"] == "Not measured"
    assert row["text"] == FILES["text"]
    assert row["stopped_by"] == "Sent back to the agent"
    assert row["check"]["enabled"] is True

    edited = _put(client, rule_id, patterns=["a", "b"], on_break="ask").json()
    assert edited["check"]["patterns"] == ["a", "b"]
    assert edited["stopped_by"] == "Asks you"

    off = client.delete(CHECK_PATH.format(slug="planner", rule_id=rule_id)).json()
    assert off["stopped_by"] == "Nothing"
    # What it said is kept, for turning it on again.
    assert off["check"]["patterns"] == ["a", "b"]
    assert off["check"]["enabled"] is False


@pytest.mark.parametrize(
    ("body", "field"), [({"text": " "}, "text"), ({"patterns": []}, "patterns")]
)
def test_an_empty_field_is_refused_by_name_and_nothing_is_saved(
    client: TestClient, db_session: Session, rules, body, field
):
    refused = _put(client, rules[0].id, **body)
    assert refused.status_code == 422
    assert refused.json()["detail"]["field"] == field
    assert db_session.exec(select(AgentRuleCheck)).all() == []


@pytest.mark.parametrize("source", ["guard", "folder_limit"])
@pytest.mark.parametrize("method", ["put", "delete"])
def test_a_built_in_rule_cannot_be_changed(client: TestClient, rules, source, method):
    slug = "backend_implementer"
    view = _view(client, slug)
    row = next(
        r for r in view["own_rules"] + view["every_agent_rules"] if r["source_kind"] == source
    )
    assert row["editable"] is False
    path = CHECK_PATH.format(slug=slug, rule_id=row["id"])
    refused = client.put(path, json=FILES) if method == "put" else client.delete(path)
    assert refused.status_code == 403
    assert _view(client, slug) == view


def test_another_agents_rule_is_not_found(client: TestClient, rules):
    assert _put(client, rules[0].id, slug="backend_implementer").status_code == 404


def test_every_agent_covers_one_added_later_and_can_be_narrowed_again(
    client: TestClient, db_session: Session, rules
):
    rule_id = rules[0].id
    _put(client, rule_id, every_agent=True)
    body = _view(client)
    assert _row(body, rule_id, "every_agent_rules")["check"]["every_agent"] is True
    db_session.add(StudioAgent(slug="newcomer", name="Newcomer", role_body=""))
    db_session.commit()
    assert [given.rule_id for given in checks_on(db_session, "newcomer")] == [rule_id]
    newcomer = _view(client, "newcomer")
    assert _row(newcomer, rule_id, "every_agent_rules")["check"]["enabled"] is True

    _put(client, rule_id, every_agent=False)
    assert checks_on(db_session, "newcomer") == []
    assert len(checks_on(db_session, "planner")) == 1
    assert len(db_session.exec(select(AgentRuleCheck)).all()) == 1


def test_a_command_check_says_it_does_not_hold_on_codex(client: TestClient, rules):
    rule_id = rules[0].id
    client.put(CHECK_PATH.format(slug="planner", rule_id=rule_id), json=COMMANDS)
    body = _view(client)
    for gaps in (_row(body, rule_id)["fallback_gaps"], body["check_gaps"]["commands"]):
        assert "codex" in [gap["adapter"] for gap in gaps]
    assert body["check_gaps"]["files"] == []


@pytest.mark.parametrize(
    ("first", "broken"),
    [("cd /tmp/x && git init", []), ("cd server", ["git push"]), ("ls", ["git push"])],
)
def test_a_folder_an_earlier_call_went_to_is_where_the_next_one_runs(
    db_session: Session, first, broken
):
    lines = [bash_transcript(first).replace('"t1"', '"t0"'), bash_transcript("git push")]
    run = ended_run(
        db_session, workspace(db_session).id, agent_id="planner", stdout="\n".join(lines)
    )
    spec = checked_spec(RuleCheckKind.COMMANDS, ["git push"], [], RuleBreakAction.ASK)
    assert broken_by(spec, run) == broken


def test_rewording_a_rule_settles_whether_a_reviewer_must_judge_it(client: TestClient, rules):
    rule_id = rules[0].id
    path = CHECK_PATH.format(slug="planner", rule_id=rule_id)
    for wording, reviewer in (("Never guess a premise", True), ("Never touch the locks", False)):
        assert _put(client, rule_id, text=wording).status_code == 200
        assert client.delete(path).status_code == 200
        # The read refuses to be the one that puts a stale answer right.
        shown = client.get(RULES_PATH.format(slug="planner"))
        assert shown.status_code == 200, shown.text
        row = _row(shown.json(), rule_id)
        assert row["reviewer_only"] is reviewer
        assert row["stopped_by"] == ("Needs a reviewer" if reviewer else "Nothing")


def test_past_runs_are_counted_by_the_check(client: TestClient, db_session: Session, rules):
    rule_id = rules[0].id
    ws = workspace(db_session)
    for command in ("git push", 'git commit -m "git push"', "cd /tmp/x && git init && git push"):
        ended_run(
            db_session, ws.id, agent_id="planner", stdout=bash_transcript(command, denied=True)
        )
    client.put(CHECK_PATH.format(slug="planner", rule_id=rule_id), json=COMMANDS)
    body = _view(client)
    row = _row(body, rule_id)
    # Refused or not, it was tried: a break on Codex is counted the same way.
    assert (row["broken_count"], row["measured_count"]) == (1, 3)
    path = RULES_PATH.format(slug="planner") + f"/{rule_id}/breaks"
    (broke,) = client.get(path).json()["runs"]
    assert "git push" in broke["did"]


def test_a_required_tool_is_only_counted_from_when_calls_were_recorded(
    client: TestClient, db_session: Session, rules
):
    rule_id = rules[0].id
    ws = workspace(db_session)
    called = ended_run(db_session, ws.id, agent_id="planner")
    record_tool_call(db_session, called, "mcp__loregarden__loregarden_find_code")
    db_session.execute(text("UPDATE mcp_tool_calls SET created_at = '2020-01-01'"))
    db_session.commit()
    denied = ended_run(db_session, ws.id, agent_id="planner")
    record_tool_call(db_session, denied, "mcp__loregarden__loregarden_find_code", decision="denied")
    _put(client, rule_id, kind="required_tool", patterns=["loregarden_find_code"])
    body = _view(client)
    assert (_row(body, rule_id)["broken_count"], _row(body, rule_id)["measured_count"]) == (1, 2)


def test_a_check_that_cannot_be_read_is_shown_and_given_as_unreadable(
    client: TestClient, db_session: Session, rules
):
    rule_id = rules[0].id
    _put(client, rule_id)
    db_session.execute(text("UPDATE agent_rule_checks SET patterns_json = '[1, '"))
    db_session.commit()
    row = _row(_view(client), rule_id)
    assert row["stopped_by"] == "Check cannot be read"
    assert row["check"]["problem"]
    (given,) = checks_on(db_session, "planner")
    assert given.spec is None and given.problem


def test_a_run_keeps_the_checks_it_started_with(client: TestClient, db_session: Session, rules):
    _put(client, rules[0].id)
    ws = workspace(db_session)
    run = ended_run(db_session, ws.id, agent_id="planner")
    give_checks(db_session, run)
    db_session.commit()
    client.delete(CHECK_PATH.format(slug="planner", rule_id=rules[0].id))
    assert [given.rule for given in given_checks(db_session, run)] == [FILES["text"]]


def test_an_unreadable_record_on_a_run_is_not_an_empty_one(db_session: Session, rules):
    run = ended_run(db_session, workspace(db_session).id, agent_id="planner")
    db_session.add(AgentRunRuleChecks(run_id=run.id, checks_json="{"))
    db_session.commit()
    (given,) = given_checks(db_session, run)
    assert given.problem


def test_only_command_checks_reach_the_agents_process(
    client: TestClient, db_session: Session, rules
):
    _put(client, rules[0].id)
    assert command_check_env(checks_on(db_session, "planner"), "/repo") == {}
    client.put(
        CHECK_PATH.format(slug="planner", rule_id=rules[1].id), json={**COMMANDS, "text": "No"}
    )
    configured = json.loads(
        command_check_env(checks_on(db_session, "planner"), "/repo")[RULE_CHECKS_ENV]
    )
    assert configured["repo"] == "/repo"
    assert [check["patterns"] for check in configured["checks"]] == [["git push"]]


def test_a_check_outlives_its_agents_rules_being_refilled(
    client: TestClient, db_session: Session, rules
):
    gates = {"gate_checks": [{"kind": "workflow_gate", "title": "Plan agreed", "impact": "Holds"}]}
    client.patch("/api/studio/agents/planner", json=gates)
    db_session.expire_all()
    gate = next(r for r in own_rows(db_session, "planner") if r.source_kind == "gate_check")
    _put(client, gate.id, text=gate.text)
    changed = client.patch("/api/studio/agents/planner", json=gates)
    assert changed.status_code == 200, changed.text
    body = _view(client)
    assert _row(body, gate.id)["check"]["enabled"] is True
    assert [row["text"] for row in body["own_rules"]].count(gate.text) == 1


def test_deleting_an_agent_keeps_a_check_that_covers_every_agent(
    client: TestClient, db_session: Session
):
    db_session.add(StudioAgent(slug="leaving", name="Leaving", role_body=""))
    rows = [
        AgentRule(agent_slug="leaving", source_kind="role_body", text=words, stopped_by="Nothing")
        for words in ("Mine", "Everyone's")
    ]
    db_session.add_all(rows)
    db_session.commit()
    mine, shared = (row.id for row in rows)
    _put(client, mine, slug="leaving", text="Mine")
    _put(client, shared, slug="leaving", text="Everyone's", every_agent=True)
    deleted = client.delete("/api/studio/agents/leaving")
    assert deleted.status_code in (200, 204), deleted.text
    db_session.expire_all()
    assert db_session.get(AgentRule, mine) is None
    assert db_session.get(AgentRule, shared).every_agent is True
    assert [check.rule_id for check in db_session.exec(select(AgentRuleCheck)).all()] == [shared]


def test_the_migration_makes_both_tables_empty_and_can_run_twice(isolated_db):
    with isolated_db.begin() as conn:
        conn.execute(text("DROP TABLE agent_run_rule_checks"))
        conn.execute(text("DROP TABLE agent_rule_checks"))
        m_agent_rule_checks(conn)
        m_agent_rule_checks(conn)
        for model in (AgentRuleCheck, AgentRunRuleChecks):
            name = model.__tablename__
            assert conn.execute(text(f"SELECT count(*) FROM {name}")).scalar() == 0
            columns = {column["name"] for column in inspect(conn).get_columns(name)}
            assert columns == set(model.__table__.columns.keys())
