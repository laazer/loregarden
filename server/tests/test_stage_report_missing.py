"""A pass that leaves a required record unwritten is held open, not turned into another run."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents import stage_report_stop_hook as hook
from loregarden.agents.stage_report_criteria import ledger
from loregarden.mcp.caller import RUN_ID_ENV
from loregarden.models.domain import AgentRun, Artifact, RunStatus
from loregarden.services.block_catalog_notice import record_component_set_not_checked
from loregarden.services.ux_answers import UI_DESIGN_AGENT_ID
from sqlmodel import select
from tests.test_stage_report_criteria import PASS
from tests.test_stage_verdict import _handoff, _item, _ticket

WAIVING = PASS.replace(
    '"confidence": 0.9',
    '"confidence": 0.9, "waivers": [{"name": "handoff:test_suite_complete incomplete", '
    '"reason": "the suite belongs to the next stage"}]',
)
REWORK = PASS.replace('"pass"', '"needs_rework"')


@pytest.fixture(autouse=True)
def state_dir(tmp_path: Path):
    with mock.patch.object(hook, "_STATE_DIR", tmp_path / "state"):
        yield


def _run(session, ticket, agent_id: str) -> AgentRun:
    run = AgentRun(
        run_code=f"r-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key=ticket.workflow_stage_key,
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    return run


def _database(session) -> Path:
    return Path(session.get_bind().url.database)


def _stop(session, run: AgentRun, message: str) -> str | None:
    session.commit()
    stop_input = hook.StopHookInput(session_id="s", last_assistant_message=message)
    with mock.patch.dict(os.environ, {RUN_ID_ENV: run.id}):
        return hook.decide(stop_input, [], db_path=_database(session))


def test_everything_missing_is_asked_for_at_once_with_the_tool_that_writes_it(
    db_session, tmp_path, git_repo
):
    ticket, _, _ = _ticket(
        db_session,
        tmp_path,
        required_evidence=["real_surface"],
        repo_path=str(git_repo),
        agent_id="spec",
        stage_key="spec",
    )
    _handoff(db_session, ticket, [_item(status="incomplete")], from_agent="spec")
    run = _run(db_session, ticket, "spec")

    reason = _stop(db_session, run, PASS)

    assert reason is not None
    assert "handoff:test_suite_complete incomplete" in reason
    assert "loregarden_write_handoff" in reason
    assert "evidence:real_surface missing" in reason
    assert "loregarden_attach_evidence" in reason


def test_a_design_pass_with_no_ux_answers_is_held_until_they_are_recorded(db_session, tmp_path):
    ticket, _, _ = _ticket(
        db_session,
        tmp_path,
        agent_id=UI_DESIGN_AGENT_ID,
        title="Group the monitor findings by ticket",
    )
    run = _run(db_session, ticket, UI_DESIGN_AGENT_ID)

    reason = _stop(db_session, run, PASS)

    assert reason is not None and "No UX answers are recorded" in reason


def test_writing_the_record_lets_the_same_pass_end_the_turn(db_session, tmp_path):
    ticket, _, _ = _ticket(db_session, tmp_path, agent_id="spec")
    _handoff(db_session, ticket, [_item(status="incomplete")], from_agent="spec")
    run = _run(db_session, ticket, "spec")
    assert _stop(db_session, run, PASS) is not None

    _handoff(db_session, ticket, [_item(status="complete")], from_agent="spec")

    assert _stop(db_session, run, PASS) is None


@pytest.mark.parametrize("message", [WAIVING, REWORK])
def test_a_waived_name_or_a_reject_is_left_to_the_verdict(db_session, tmp_path, message):
    ticket, _, _ = _ticket(db_session, tmp_path, agent_id="spec")
    _handoff(db_session, ticket, [_item(status="incomplete")], from_agent="spec")
    run = _run(db_session, ticket, "spec")

    reason = _stop(db_session, run, message)

    assert "handoff:" not in (reason or "")


def test_a_verdict_derived_on_a_read_only_database_files_no_notice(db_session, tmp_path):
    ticket, _, _ = _ticket(db_session, tmp_path, agent_id=UI_DESIGN_AGENT_ID)
    run = _run(db_session, ticket, UI_DESIGN_AGENT_ID)

    with ledger(_database(db_session), run.id) as (session, _, held):
        assert record_component_set_not_checked(session, held, "library unreadable") is None

    assert (
        db_session.exec(
            select(Artifact).where(Artifact.kind == "component_set_not_checked")
        ).first()
        is None
    )
