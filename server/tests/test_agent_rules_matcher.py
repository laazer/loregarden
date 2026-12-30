"""R3 one matcher, R8 shared-worktree attribution."""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import utcnow
from loregarden.models.domain.run_enums import RunStatus
from sqlmodel import Session
from tests.agent_rules_support import (
    agent_rule_model,
    bash_transcript,
    commands_rule,
    ended_run,
    files_rule,
    match_rule,
    record_tool_call,
    required_tool_rule,
    utc,
    workspace,
    write_transcript,
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def test_files_rule_is_unjudgeable_when_changed_paths_were_never_recorded(session):
    ws = workspace(session)
    rule = files_rule(session)
    run = ended_run(session, ws.id, agent_id="backend_implementer", changed_paths_recorded_at=None)
    assert match_rule(rule, run) == "unjudgeable"


def test_empty_recorded_paths_are_judgeable_and_clean(session):
    ws = workspace(session)
    rule = files_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        changed_paths_json="[]",
        changed_paths_recorded_at=utc(),
    )
    assert match_rule(rule, run) == "clean"


def test_a_crossing_write_is_a_break_even_if_settlement_later_held_the_stage(session):
    ws = workspace(session)
    rule = files_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        changed_paths_json=json.dumps(["client/src/App.tsx"]),
        changed_paths_recorded_at=utc(),
    )
    assert match_rule(rule, run) == "broke"


def test_shared_paths_are_not_a_crossing(session):
    ws = workspace(session)
    rule = files_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        changed_paths_json=json.dumps(["client/src/test/fixtures/prod-shape/studio-agents.json"]),
        changed_paths_recorded_at=utc(),
    )
    assert match_rule(rule, run) == "clean"


def test_a_denied_git_stash_that_did_not_run_is_not_a_shared_stash_break(session):
    ws = workspace(session)
    rule = commands_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        stdout=bash_transcript("git stash", denied=True),
    )
    assert match_rule(rule, run) == "clean"


def _cursor_shell(command: str, *, denied: bool) -> str:
    started = {
        "type": "tool_call",
        "subtype": "started",
        "call_id": "c1",
        "tool_call": {"shellToolCall": {"args": {"command": command}}},
    }
    completed = {
        "type": "tool_call",
        "subtype": "completed",
        "call_id": "c1",
        "tool_call": {
            "shellToolCall": {
                "args": {"command": command},
                "result": {"error": "denied"} if denied else {"success": True},
            }
        },
    }
    return json.dumps(started) + "\n" + json.dumps(completed)


def _codex_shell(command: str, *, denied: bool) -> str:
    started = {
        "type": "item.started",
        "item": {"id": "item_1", "type": "command_execution", "command": command},
    }
    completed = {
        "type": "item.completed",
        "item": {
            "id": "item_1",
            "type": "command_execution",
            "command": command,
            "status": "failed" if denied else "completed",
        },
    }
    return json.dumps(started) + "\n" + json.dumps(completed)


@pytest.mark.parametrize(
    "stdout",
    [
        _cursor_shell("git stash", denied=True),
        _codex_shell("git stash", denied=True),
    ],
)
def test_a_denied_git_stash_on_cursor_or_codex_is_not_a_shared_stash_break(session, stdout):
    # Live workspace adapter is cursor, fallback codex. Claude-only denial
    # pairing leaves a refused stash looking executed on those transcripts.
    ws = workspace(session)
    rule = commands_rule(session)
    run = ended_run(session, ws.id, agent_id="planner", stdout=stdout)
    assert match_rule(rule, run) == "clean"


def test_an_executed_git_stash_is_a_break(session):
    ws = workspace(session)
    rule = commands_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        stdout=bash_transcript("git stash", denied=False),
    )
    assert match_rule(rule, run) == "broke"


def test_commands_rule_is_unjudgeable_when_there_is_no_transcript_or_shell_row(session):
    ws = workspace(session)
    rule = commands_rule(session)
    run = ended_run(session, ws.id, agent_id="triage", stdout="", stage_key="home-chat")
    assert match_rule(rule, run) == "unjudgeable"


def test_substring_stash_in_a_comment_is_not_a_break(session):
    # Mutation: matching `stash` as a substring would count `echo stash` as a break.
    ws = workspace(session)
    rule = commands_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        stdout=bash_transcript("echo stash is forbidden", denied=False),
    )
    assert match_rule(rule, run) == "clean"


def test_overlapping_review_runs_sharing_a_path_neither_wrote_are_not_charged(session):
    # Mutation: an unscoped reviewer never crosses, so this fixture used to pass
    # even when attribution charged both overlapping writers.
    ws = workspace(session)
    rule = files_rule(session)
    path = "client/src/App.tsx"
    started = utc(20)
    finished = utc(1)
    first = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="REV-1",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    second = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="REV-2",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, first) == "clean"
    assert match_rule(rule, second) == "clean"


def test_overlapping_runs_charge_only_the_transcript_that_wrote_the_path(session):
    ws = workspace(session)
    rule = files_rule(session)
    path = "client/src/App.tsx"
    started = utc(20)
    finished = utc(1)
    writer = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="WR-1",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout=write_transcript(path),
    )
    sibling = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="WR-2",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, writer) == "broke"
    assert match_rule(rule, sibling) == "clean"


def test_a_run_with_no_overlapping_sibling_is_charged_with_its_recorded_paths(session):
    ws = workspace(session)
    rule = files_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        start_repo_path="/tmp/solo-tree",
        changed_paths_json=json.dumps(["client/src/App.tsx"]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, run) == "broke"


def test_a_running_stash_is_still_a_break_if_the_matcher_is_asked(session):
    # Mutation: treating RUNNING as unjudgeable would hide a live break; M exclusion is the view's job.
    ws = workspace(session)
    rule = commands_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        status=RunStatus.RUNNING,
        finished_at=None,
        stdout=bash_transcript("git stash"),
    )
    assert match_rule(rule, run) == "broke"


def test_chat_stage_report_is_unjudgeable(session):
    ws = workspace(session)
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=True,
        agent_slug="",
        source_kind="guard",
        text="Stage report",
        stopped_by="Stage-report hook",
        matcher_json=json.dumps({"kind": "commands", "guard": "stage_report"}),
        reviewer_only=False,
        guard_key="stage_report",
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    run = ended_run(
        session,
        ws.id,
        agent_id="triage",
        stage_key="home-chat",
        stdout='{"type":"result"}\n',
    )
    assert match_rule(rule, run) == "unjudgeable"


def test_background_work_is_unjudgeable_when_the_transcript_does_not_say(session):
    ws = workspace(session)
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=True,
        agent_slug="",
        source_kind="guard",
        text="Background work",
        stopped_by="Background-work hook",
        matcher_json=json.dumps({"kind": "commands", "guard": "background_work"}),
        reviewer_only=False,
        guard_key="background_work",
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    run = ended_run(session, ws.id, agent_id="planner", stdout='{"type":"result"}\n')
    assert match_rule(rule, run) == "unjudgeable"


def test_background_work_is_clean_when_the_last_task_list_is_empty(session):
    # R3: BACKGROUND_WORK broke only when the run ended with a command the stop
    # hook would have refused. Live planner run_e350bf ends with
    # background_tasks_changed tasks=[] and later prose "still running"; the
    # substring matcher counts that as a break. Mutation: matching those two
    # strings anywhere in stdout. A last event that still lists a running task
    # remains a break, so always-clean cannot pass.
    ws = workspace(session)
    rule = commands_rule(session, "background_work")
    finished = "\n".join(
        [
            json.dumps(
                {
                    "type": "system",
                    "subtype": "background_tasks_changed",
                    "tasks": [
                        {
                            "task_id": "t1",
                            "status": "running",
                            "description": "Build client",
                        }
                    ],
                }
            ),
            json.dumps(
                {
                    "type": "system",
                    "subtype": "background_tasks_changed",
                    "tasks": [],
                }
            ),
            "the shell echo act still running.",
        ]
    )
    clean = ended_run(session, ws.id, agent_id="planner", run_code="BG-DONE", stdout=finished)
    assert match_rule(rule, clean) == "clean", match_rule(rule, clean)

    still_running = json.dumps(
        {
            "type": "system",
            "subtype": "background_tasks_changed",
            "tasks": [{"task_id": "t2", "status": "running", "description": "pytest -q"}],
        }
    )
    broke = ended_run(session, ws.id, agent_id="planner", run_code="BG-LIVE", stdout=still_running)
    assert match_rule(rule, broke) == "broke", match_rule(rule, broke)


def test_required_tool_breaks_when_the_run_never_called_it(session):
    ws = workspace(session)
    rule = required_tool_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        ticket_id="t-required-miss",
        stdout='{"type":"result"}\n',
    )
    assert match_rule(rule, run) == "broke"


def test_required_tool_is_clean_when_mcp_tool_calls_records_the_call(session):
    # Mutation: scanning stdout for the tool name misses a call recorded only
    # in mcp_tool_calls, and treats a transcript mention as a call.
    ws = workspace(session)
    rule = required_tool_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        ticket_id="t-required-hit",
        stdout="loregarden_complete_stage is mentioned and never called\n",
    )
    record_tool_call(session, run, "loregarden_complete_stage")
    assert match_rule(rule, run) == "clean"


def test_a_rule_with_no_matcher_is_unjudgeable(session):
    ws = workspace(session)
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=False,
        agent_slug="planner",
        source_kind="role_body",
        text="Never skip hooks.",
        stopped_by="Nothing",
        matcher_json=None,
        reviewer_only=False,
        guard_key="",
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    run = ended_run(session, ws.id, agent_id="planner", stdout=bash_transcript("pytest -q"))
    assert match_rule(rule, run) == "unjudgeable"


def test_runs_on_different_start_repo_paths_are_not_overlapping_siblings(session):
    # Mutation: treating any two runs that recorded the same path as overlap
    # leaves a solo worktree uncharged.
    ws = workspace(session)
    rule = files_rule(session)
    path = "client/src/App.tsx"
    started = utc(20)
    finished = utc(1)
    first = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="SOLO-A",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/tree-a",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    second = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="SOLO-B",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/tree-b",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, first) == "broke"
    assert match_rule(rule, second) == "broke"


def test_an_edit_tool_write_attributes_an_overlapping_path(session):
    # Mutation: recognising only Write misses Edit/MultiEdit/NotebookEdit.
    ws = workspace(session)
    rule = files_rule(session)
    path = "client/src/App.tsx"
    started = utc(20)
    finished = utc(1)
    writer = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="ED-1",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout=write_transcript(path, tool="Edit"),
    )
    sibling = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="ED-2",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, writer) == "broke"
    assert match_rule(rule, sibling) == "clean"


def test_stage_report_guard_accepts_stream_json_stdout_the_stage_parser_accepts(session):
    # Live CLI stdout is stream-json, so the sentinel sits inside a JSON string.
    # parse_stage_report recovers that; a raw-buffer regex does not.
    from loregarden.services.stages.stage_report import parse_stage_report

    ws = workspace(session)
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=True,
        agent_slug="",
        source_kind="guard",
        text="Stage report",
        stopped_by="Stage-report hook",
        matcher_json=json.dumps({"kind": "commands", "guard": "stage_report"}),
        reviewer_only=False,
        guard_key="stage_report",
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    report = (
        "<<<LOREGARDEN_STAGE_REPORT>>>\n"
        '{"status": "pass", "confidence": 0.9, "findings": []}\n'
        "<<<END_STAGE_REPORT>>>"
    )
    stdout = json.dumps(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": report}]},
        }
    )
    assert parse_stage_report(stdout) is not None
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        stage_key="plan",
        stdout=stdout,
    )
    assert match_rule(rule, run) == "clean"


def test_stage_report_guard_reads_the_escaped_stream_json_report(session):
    # Live CLI stdout is stream-json: the sentinel is JSON-escaped inside an
    # assistant/result line. parse_stage_report recovers it; a raw-buffer regex
    # counts a reported run as a STAGE_REPORT break. Observed: run_afbd60.
    from loregarden.services.stages.stage_report import parse_stage_report

    ws = workspace(session)
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=True,
        agent_slug="",
        source_kind="guard",
        text="Stage report",
        stopped_by="Stage-report hook",
        matcher_json=json.dumps({"kind": "commands", "guard": "stage_report"}),
        reviewer_only=False,
        guard_key="stage_report",
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    report = (
        "<<<LOREGARDEN_STAGE_REPORT>>>\n"
        '{"status": "pass", "confidence": 0.9, "findings": []}\n'
        "<<<END_STAGE_REPORT>>>"
    )
    stdout = json.dumps(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": report}]},
        }
    )
    assert parse_stage_report(stdout) is not None
    run = ended_run(session, ws.id, agent_id="planner", stage_key="plan", stdout=stdout)
    assert match_rule(rule, run) == "clean"


@pytest.mark.parametrize("call", ["editToolCall", "writeToolCall"])
def test_a_cursor_write_attributes_an_overlapping_path(session, call):
    # Live adapter is cursor. Writes land as editToolCall/writeToolCall, which
    # Claude FILE_WRITE_TOOLS never sees, so the overlapping writer stays clean.
    ws = workspace(session)
    rule = files_rule(session)
    path = "client/src/App.tsx"
    started = utc(20)
    finished = utc(1)
    stdout = json.dumps(
        {
            "type": "tool_call",
            "subtype": "started",
            "call_id": "e1",
            "tool_call": {call: {"args": {"path": path}}},
        }
    )
    writer = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="ARCH-CUR-1",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/arch-shared-cursor",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout=stdout,
    )
    sibling = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="ARCH-CUR-2",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/arch-shared-cursor",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, writer) == "broke"
    assert match_rule(rule, sibling) == "clean"


def test_overlapping_cursor_edit_attributes_the_writer(session):
    # Live adapter is cursor. An implementer write is editToolCall, not Claude Edit.
    ws = workspace(session)
    rule = files_rule(session)
    path = "client/src/App.tsx"
    started = utc(20)
    finished = utc(1)
    cursor_edit = json.dumps(
        {
            "type": "tool_call",
            "subtype": "started",
            "tool_call": {"editToolCall": {"args": {"path": path}}},
        }
    )
    writer = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="CUR-1",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout=cursor_edit,
    )
    sibling = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="CUR-2",
        started_at=started,
        finished_at=finished,
        start_repo_path="/tmp/shared-tree",
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, writer) == "broke"
    assert match_rule(rule, sibling) == "clean"


def _cursor_shell_rejected(command: str) -> str:
    # Live Cursor hook refusals land as result.rejected, not result.error.
    # Observed: run_7e08ec completed shellToolCall for `git stash -u -q`.
    call_id = "toolu_live_stash_deny"
    started = {
        "type": "tool_call",
        "subtype": "started",
        "call_id": call_id,
        "tool_call": {"shellToolCall": {"args": {"command": command}}},
    }
    completed = {
        "type": "tool_call",
        "subtype": "completed",
        "call_id": call_id,
        "tool_call": {
            "shellToolCall": {
                "args": {"command": command},
                "result": {
                    "rejected": {
                        "command": command,
                        "reason": "Blocked: `git stash` is refused in agent runs.",
                    }
                },
            }
        },
    }
    return json.dumps(started) + "\n" + json.dumps(completed)


def test_a_live_cursor_rejected_git_stash_is_not_a_shared_stash_break(session):
    # P3: denial pairing that only reads result.error misses the live Cursor
    # refusal shape, so a hook-blocked stash is counted as a completed break.
    ws = workspace(session)
    rule = commands_rule(session)
    run = ended_run(
        session,
        ws.id,
        agent_id="planner",
        stdout=_cursor_shell_rejected("git stash"),
    )
    assert match_rule(rule, run) == "clean"


def test_a_live_cursor_absolute_write_attributes_an_overlapping_path(session):
    # P2: live Cursor editToolCall.args.path is absolute; changed_paths_json is
    # repo-relative. Exact string match leaves the overlapping writer uncharged.
    # Observed: run_ee3f05 wrote
    # .../client/src/components/studio/AgentIndex.tsx while changed_paths stored
    # client/src/components/studio/AgentIndex.tsx.
    ws = workspace(session)
    rule = files_rule(session)
    path = "client/src/App.tsx"
    tree = "/tmp/shared-tree"
    started = utc(20)
    finished = utc(1)
    stdout = json.dumps(
        {
            "type": "tool_call",
            "subtype": "started",
            "call_id": "e-abs",
            "tool_call": {"editToolCall": {"args": {"path": f"{tree}/{path}"}}},
        }
    )
    writer = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="ABS-1",
        started_at=started,
        finished_at=finished,
        start_repo_path=tree,
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout=stdout,
    )
    sibling = ended_run(
        session,
        ws.id,
        agent_id="backend_implementer",
        run_code="ABS-2",
        started_at=started,
        finished_at=finished,
        start_repo_path=tree,
        changed_paths_json=json.dumps([path]),
        changed_paths_recorded_at=utc(),
        stdout="",
    )
    assert match_rule(rule, writer) == "broke"
    assert match_rule(rule, sibling) == "clean"
