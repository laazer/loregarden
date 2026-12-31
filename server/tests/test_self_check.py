"""An implementer's pass answers for each criterion on what reviewers send work back for."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents import self_check
from loregarden.agents import stage_report_stop_hook as hook
from loregarden.mcp.caller import RUN_ID_ENV
from loregarden.models.domain import AgentRun, RunStatus
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.stages.stage_report import parse_stage_report
from tests.factories import make_workspace_ticket

CRITERIA = ["The list updates live", "Every route refuses it"]
FULL = {"reached_from": "RunsListView", "siblings": "grep: none left", "checked": "ran it, 200"}


@pytest.fixture(autouse=True)
def state_dir(tmp_path: Path):
    with mock.patch.object(hook, "_STATE_DIR", tmp_path / "state"):
        yield


def _run(session, agent_id: str, criteria: list[str] | None = None) -> tuple[AgentRun, object]:
    ticket = make_workspace_ticket(session, "self-check")
    ticket.acceptance_criteria_json = serialize_criteria(CRITERIA if criteria is None else criteria)
    run = AgentRun(
        run_code="r-self-check",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key="implement",
        status=RunStatus.RUNNING,
    )
    session.add_all([ticket, run])
    session.commit()
    return run, ticket


def _report(entries: object, status: str = "pass") -> str:
    payload = {"status": status, "confidence": 0.9, "self_check": entries}
    return f"<<<LOREGARDEN_STAGE_REPORT>>>\n{json.dumps(payload)}\n<<<END_STAGE_REPORT>>>"


def _stop(session, run: AgentRun, message: str) -> str | None:
    stop_input = hook.StopHookInput(session_id="s", last_assistant_message=message)
    with mock.patch.dict(os.environ, {RUN_ID_ENV: run.id}):
        return hook.decide(stop_input, [], db_path=Path(session.get_bind().url.database))


def test_a_pass_names_each_criterion_it_did_not_answer(db_session):
    run, _ = _run(db_session, "backend_implementer")

    reason = _stop(db_session, run, _report([{"criterion": 1, **FULL}]))

    assert reason is not None
    assert "2. Every route refuses it" in reason
    assert "1. The list updates live" not in reason
    assert '"self_check"' in reason


@pytest.mark.parametrize("blank", ["reached_from", "siblings", "checked"])
def test_an_entry_with_a_blank_part_is_no_answer(db_session, blank):
    run, _ = _run(db_session, "fullstack_implementer", CRITERIA[:1])

    reason = _stop(db_session, run, _report([{"criterion": 1, **FULL, blank: "  "}]))

    assert reason is not None and "1. The list updates live" in reason


def test_an_answered_pass_ends_the_turn(db_session):
    run, _ = _run(db_session, "backend_implementer")

    assert _stop(db_session, run, _report([{"criterion": n, **FULL} for n in (1, 2)])) is None


@pytest.mark.parametrize(
    ("agent_id", "criteria"), [("verifier", CRITERIA), ("backend_implementer", [])]
)
def test_nothing_is_asked_where_it_does_not_apply(db_session, agent_id, criteria):
    run, ticket = _run(db_session, agent_id, criteria)

    assert _stop(db_session, run, _report([])) is None
    assert self_check.build_self_check_context(ticket, run) == ""


def test_the_prompt_asks_for_it_up_front_with_the_numbers_the_hook_uses(db_session):
    run, ticket = _run(db_session, "frontend_implementer")

    body = self_check.build_self_check_context(ticket, run)

    assert "1. The list updates live\n2. Every route refuses it" in body
    assert '"self_check"' in body


@pytest.mark.parametrize("entries", ["not a list", [3], [{"criterion": "x"}], None])
def test_a_malformed_self_check_never_costs_the_report_its_status(entries):
    report = parse_stage_report(_report(entries))

    assert report is not None
    assert report.status == "pass"
    assert report.self_check == []
