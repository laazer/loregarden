"""What each ended run did is kept, and a Rules read judges it without its transcript.

The danger in a kept copy is a count that is quietly wrong: a run nobody read shown
as one that broke nothing, or an answer from before a rule changed.
"""

from __future__ import annotations

import json

import pytest
from loregarden.agents.rule_command_guard import Walk, broken_pattern, nothing_on_disk
from loregarden.db.versions.agent_run_digests import m_agent_run_digests
from loregarden.models.domain import AgentRun
from loregarden.models.domain.agent_rules_tables import (
    AgentRule,
    AgentRuleCheck,
    RuleBreakAction,
    RuleCheckKind,
)
from loregarden.models.domain.run_digest_tables import AgentRunDigest
from loregarden.models.domain.run_enums import RunStatus
from loregarden.services import run_digest_store
from loregarden.services.agent_rules import guard_judging, view
from loregarden.services.agent_rules.check_match import _to_judge
from loregarden.services.agent_rules.check_spec import checked_spec
from loregarden.services.agent_rules.matcher import MatchRead, match_rule
from loregarden.services.agent_rules.past_runs import PastRuns
from loregarden.services.agent_rules.run_digest import DIGEST_VERSION, ShellCall
from loregarden.services.agent_rules.try_check import try_check
from loregarden.services.invariants import run_invariant
from loregarden.services.run_digest_store import ENDED_RUNS_HAVE_A_DIGEST
from loregarden.services.runs.run_state import claim
from sqlalchemy import event, inspect, text
from sqlmodel import Session, delete, select
from tests.agent_rules_support import (
    add_agent,
    bash_transcript,
    commands_rule,
    ended_run,
    files_rule,
    record_tool_call,
    required_tool_rule,
    workspace,
    write_transcript,
)

SLUG = "digest-agent"


@pytest.fixture(name="ws")
def ws_fixture(db_session: Session):
    add_agent(db_session, SLUG)
    return workspace(db_session)


def _run(session: Session, ws, stdout: str, **fields) -> AgentRun:
    return ended_run(session, ws.id, agent_id=SLUG, stdout=stdout, **fields)


def _digest(session: Session, run: AgentRun) -> AgentRunDigest | None:
    session.expire_all()
    return session.get(AgentRunDigest, run.id)


def _row(session: Session, rule: AgentRule) -> tuple[int, int, str, int]:
    """Broken, measured, what the cell says, and the runs no count covers."""
    session.expire_all()
    shown = view.agent_rules_view(session, SLUG)
    row = next(r for r in shown.own_rules + shown.every_agent_rules if r.id == rule.id)
    return row.broken_count, row.measured_count, row.broken_label, shown.unmeasured_runs


def _index(session: Session) -> tuple[int | None, int]:
    session.expire_all()
    counted = view.agent_rule_break_index(session)
    return counted.breaks[SLUG], counted.unmeasured_runs


def _forget(session: Session) -> None:
    session.exec(delete(AgentRunDigest))
    session.commit()


# --- written as the run ends -------------------------------------------------------


def test_a_run_gets_its_digest_when_it_ends_and_not_before(db_session: Session, ws):
    run = _run(db_session, ws, bash_transcript("git stash"), status=RunStatus.RUNNING)
    assert _digest(db_session, run) is None

    run.status = RunStatus.SUCCEEDED
    db_session.add(run)
    db_session.commit()

    kept = _digest(db_session, run)
    assert kept is not None
    assert kept.digest_version == DIGEST_VERSION
    assert json.loads(kept.commands_json) == [["git stash", False]]
    assert json.loads(kept.guards_json)["shared_stash"][1] is True


def test_a_run_whose_end_was_claimed_in_sql_gets_its_digest(db_session: Session, ws):
    run = _run(db_session, ws, bash_transcript("ls"), status=RunStatus.RUNNING, finished_at=None)
    assert claim(db_session, run, RunStatus.FAILED, caller="test")
    run.finished_at = run.started_at
    db_session.add(run)
    db_session.commit()

    assert _digest(db_session, run) is not None


def test_a_run_ends_even_when_its_digest_cannot_be_made(
    db_session: Session, ws, monkeypatch, caplog
):
    rule = commands_rule(db_session)

    def broken(_stdout: str):
        raise ValueError("no")

    with monkeypatch.context() as patched:
        patched.setattr(run_digest_store, "digest_values", broken)
        run = _run(db_session, ws, bash_transcript("git stash"))
    assert run.status is RunStatus.SUCCEEDED
    assert "has no digest" in caplog.text
    assert _row(db_session, rule) == (0, 0, "Not measured", 1)

    run_invariant(db_session, ENDED_RUNS_HAVE_A_DIGEST)
    assert _row(db_session, rule)[:2] == (1, 1)


def test_deleting_a_run_deletes_its_digest(db_session: Session, ws):
    run = _run(db_session, ws, bash_transcript("ls"))
    run_id = run.id
    db_session.exec(delete(AgentRun).where(AgentRun.id == run_id))
    db_session.commit()
    assert db_session.exec(select(AgentRunDigest.run_id)).all() == []


# --- the runs from before there were digests ---------------------------------------


def test_the_backfill_brings_every_count_back(db_session: Session, ws, monkeypatch):
    rule = commands_rule(db_session)
    for command in ("git stash", "ls", "git stash pop"):
        _run(db_session, ws, bash_transcript(command))
    before = _row(db_session, rule)
    assert before[:2] == (2, 3)
    _forget(db_session)

    assert _row(db_session, rule) == (0, 0, "Not measured", 3)
    assert _index(db_session) == (None, 3)

    monkeypatch.setattr(run_digest_store, "REPAIR_BATCH", 2)
    run_invariant(db_session, ENDED_RUNS_HAVE_A_DIGEST)
    assert _row(db_session, rule)[3] == 1, "a pass reads one batch"
    run_invariant(db_session, ENDED_RUNS_HAVE_A_DIGEST)
    assert _row(db_session, rule) == before
    assert ENDED_RUNS_HAVE_A_DIGEST.detect(db_session) == []


def test_one_transcript_that_cannot_be_read_does_not_hold_back_the_rest(
    db_session: Session, ws, monkeypatch
):
    bad = _run(db_session, ws, bash_transcript("echo bad"))
    good = _run(db_session, ws, bash_transcript("echo good"))
    _forget(db_session)
    real = run_digest_store.digest_values

    def picky(stdout: str):
        if "echo bad" in stdout:
            raise ValueError("no")
        return real(stdout)

    monkeypatch.setattr(run_digest_store, "digest_values", picky)
    run_invariant(db_session, ENDED_RUNS_HAVE_A_DIGEST)
    assert _digest(db_session, bad) is None
    assert _digest(db_session, good) is not None


# --- a digest that cannot be used --------------------------------------------------


@pytest.mark.parametrize(
    "damage",
    [
        {"digest_version": DIGEST_VERSION - 1},
        {"written_json": "{"},
        {"guards_json": "[]"},
    ],
)
def test_a_run_with_an_unusable_digest_is_not_measured(db_session: Session, ws, damage):
    rule = commands_rule(db_session)
    _run(db_session, ws, bash_transcript("git stash"))
    unusable = _run(db_session, ws, bash_transcript("git stash"))
    kept = _digest(db_session, unusable)
    kept.sqlmodel_update(damage)
    db_session.add(kept)
    db_session.commit()

    broken, measured, _, unmeasured = _row(db_session, rule)
    assert (broken, measured, unmeasured) == (1, 1, 1)
    assert _index(db_session)[1] == 1


def test_commands_that_cannot_be_read_leave_the_run_unmeasured(db_session: Session, ws):
    rule = _checked_rule(db_session, "commands", ["git push"])
    run = _run(db_session, ws, bash_transcript("git push"))
    assert _row(db_session, rule)[:2] == (1, 1)
    kept = _digest(db_session, run)
    kept.commands_json = "not json"
    db_session.add(kept)
    db_session.commit()

    assert _row(db_session, rule) == (0, 0, "Not measured", 1)


# --- a rule, a check or a guard that changed ---------------------------------------


def _checked_rule(session: Session, kind: str, patterns: list[str]) -> AgentRule:
    rule = AgentRule(
        every_agent=False,
        agent_slug=SLUG,
        source_kind="role_body",
        text="A rule",
        stopped_by="Nothing",
        matcher_json=None,
        guard_key="",
    )
    session.add(rule)
    session.flush()
    session.add(
        AgentRuleCheck(
            rule_id=rule.id,
            agent_slug=SLUG,
            kind=kind,
            patterns_json=json.dumps(patterns),
            exceptions_json="[]",
            on_break="record",
        )
    )
    session.commit()
    return rule


def test_trying_a_check_counts_kept_runs_and_says_which_it_could_not(db_session: Session, ws):
    refused = "Blocked by a rule set in Agent Studio: `git push` is refused in this run."
    _run(db_session, ws, bash_transcript("git push") + "\n" + refused)
    unread = _run(db_session, ws, bash_transcript("git push"))
    db_session.exec(delete(AgentRunDigest).where(AgentRunDigest.run_id == unread.id))
    db_session.commit()
    spec = checked_spec(RuleCheckKind.COMMANDS, ["git push"], [], RuleBreakAction.RECORD)

    tried = try_check(db_session, SLUG, spec, every_agent=False)
    assert [run.did for run in tried.runs] == ["Was refused git push"]
    assert (tried.measured_count, tried.ended_count, tried.unmeasured_runs) == (1, 2, 1)


def test_a_changed_check_is_counted_over_past_runs_at_once(db_session: Session, ws):
    rule = _checked_rule(db_session, "commands", ["git push"])
    _run(db_session, ws, bash_transcript("git push origin main"))
    _run(db_session, ws, bash_transcript("npm publish"))
    _run(db_session, ws, bash_transcript("npm publish --tag next"))
    assert _row(db_session, rule)[:2] == (1, 3)
    # The index adds up every rule the agent has, the built-in ones included.
    others = _index(db_session)[0] - 1

    check = db_session.exec(select(AgentRuleCheck)).one()
    check.patterns_json = json.dumps(["npm publish"])
    db_session.add(check)
    db_session.commit()
    assert _row(db_session, rule)[:2] == (2, 3)
    assert _index(db_session) == (others + 2, 0)


def test_a_rule_given_another_guard_is_counted_by_that_guard(db_session: Session, ws):
    rule = commands_rule(db_session)
    _run(db_session, ws, bash_transcript("git stash"))
    _run(db_session, ws, bash_transcript("git commit --no-" + "verify -m x"))
    _run(db_session, ws, bash_transcript("git commit --no-" + "verify -m y"))
    assert _row(db_session, rule)[:2] == (1, 3)

    rule = db_session.get(AgentRule, rule.id)
    rule.matcher_json = json.dumps({"kind": "commands", "guard": "hook_bypass"})
    db_session.add(rule)
    db_session.commit()
    assert _row(db_session, rule)[:2] == (2, 3)


def test_an_answer_from_another_version_of_a_guard_is_not_believed(db_session: Session, ws):
    rule = commands_rule(db_session)
    run = _run(db_session, ws, bash_transcript("git stash"))
    kept = _digest(db_session, run)
    judged = json.loads(kept.guards_json)
    judged["shared_stash"] = ["an older guard", False]
    kept.guards_json = json.dumps(judged)
    db_session.add(kept)
    db_session.commit()

    assert _row(db_session, rule)[:2] == (1, 1), "judged again from the commands"
    assert [one.subject_id for one in ENDED_RUNS_HAVE_A_DIGEST.detect(db_session)] == [run.id]
    run_invariant(db_session, ENDED_RUNS_HAVE_A_DIGEST)
    current = guard_judging.guard_version(guard_judging.RuntimeGuard.SHARED_STASH)
    assert json.loads(_digest(db_session, run).guards_json)["shared_stash"] == [current, True]


# --- the same answer as the transcript gives, without opening it -------------------


def test_a_kept_run_is_judged_as_its_transcript_is(db_session: Session, ws):
    report = json.dumps({"type": "system", "subtype": "background_tasks_changed", "tasks": []})
    running = report.replace("[]", '[{"status": "running"}]')
    texts = [
        "",
        report,
        running,
        bash_transcript("git stash"),
        bash_transcript("git stash", denied=True),
        bash_transcript("pkill -f python"),
        bash_transcript("curl http://127.0.0.1:8000/api/tickets"),
        write_transcript("client/a.ts"),
        "not a transcript",
    ]
    for stdout in texts:
        run = _run(db_session, ws, stdout)
    record_tool_call(db_session, run, "mcp__loregarden__loregarden_complete_stage")
    shell = _run(db_session, ws, "")
    record_tool_call(db_session, shell, "Bash")
    guards = [guard.value for guard in guard_judging.RuntimeGuard]
    rules = [files_rule(db_session, agent_slug=SLUG), required_tool_rule(db_session)]
    rules += [
        AgentRule(
            id=f"by-{guard}",
            text=guard,
            matcher_json=json.dumps({"kind": "commands", "guard": guard}),
        )
        for guard in guards
    ]

    past = PastRuns(db_session, [SLUG])
    kept, fresh = MatchRead(past), MatchRead()
    assert len(past.runs) == len(texts) + 1
    for run in past:
        whole = db_session.get(AgentRun, run.id)
        for rule in rules:
            assert match_rule(rule, run, kept) == match_rule(rule, whole, fresh), (
                rule.text,
                whole.stdout,
            )
    assert past.unmeasured == set()


def test_a_rules_read_opens_no_transcript(db_session: Session, ws):
    commands_rule(db_session)
    files_rule(db_session, agent_slug=SLUG)
    _checked_rule(db_session, "commands", ["git push"])
    for command in ("git stash", "git push"):
        _run(db_session, ws, bash_transcript(command))
    view.agent_rules_view(db_session, SLUG)  # fills the stored rules
    db_session.expire_all()
    asked: list[str] = []
    engine = db_session.get_bind()

    def note(_conn, _cursor, statement, *_rest):
        asked.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        view.agent_rules_view(db_session, SLUG)
        view.agent_rule_break_index(db_session)
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert any("agent_run_digests" in one for one in asked)
    assert [one for one in asked if "stdout" in one] == []


# --- which commands a check has to read --------------------------------------------

_SAID = [
    "git push",
    'g"it" pu\\sh origin',
    "git \\\npush",
    "/usr/bin/git -C /x push --force",
    "cd /tmp && git init t && cd t",
    "git push",
    "echo 'git push'",
    "timeout 5 npm publish",
    "npm 'publish' --dry-run",
    "deploy it\\'s",
    "deploy ]x",
    "deploy bx",
    "ls",
]


@pytest.mark.parametrize(
    "patterns",
    [
        ["git push"],
        ["g* push"],
        ["git push --force"],
        ["npm publish"],
        ["/usr/local/bin/npm pub*"],
        ['deploy "it\'s"'],
        ["deploy []a]x"],
        ["deploy [!]a]x"],
        ["deploy ?x"],
        ["nothing here"],
        ["npm publish", "git push"],
    ],
)
def test_leaving_out_commands_never_changes_which_ones_break(patterns):
    def broken(calls: list[ShellCall]) -> list[str]:
        walk, here, found = Walk("/repo", nothing_on_disk), "/repo", []
        for call in calls:
            if broken_pattern(walk, patterns, call.command, here):
                found.append(call.command)
            here = walk.left_in or "/repo"
        return found

    calls = [ShellCall(command, False) for command in _SAID]
    assert broken(_to_judge(patterns, calls)) == broken(calls)


# --- the schema --------------------------------------------------------------------


def test_the_migration_makes_the_table_and_the_index_the_model_has(db_session: Session):
    engine = db_session.get_bind()

    def shape():
        looked = inspect(engine)
        columns = {c["name"]: c["nullable"] for c in looked.get_columns("agent_run_digests")}
        indexes = {i["name"]: i["column_names"] for i in looked.get_indexes("agent_runs")}
        return columns, indexes["ix_agent_runs_rule_reads"]

    from_the_model = shape()
    db_session.commit()
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE agent_run_digests"))
        conn.execute(text("DROP INDEX ix_agent_runs_rule_reads"))
        m_agent_run_digests(conn)
        m_agent_run_digests(conn)
    assert shape() == from_the_model
