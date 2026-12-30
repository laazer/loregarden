"""A lane that passed but broke a rule check runs again, and the other lanes do not."""

from __future__ import annotations

from loregarden.models.domain import (
    AgentRun,
    AgentRunRuleChecks,
    OrchestrationRun,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.agent_rules_tables import RuleBreakAction, RuleCheckKind
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.external_harness import begin_external_stage, finish_external_stage
from loregarden.services.rework_cap_checks import pauses_on_uncharged_rounds
from loregarden.services.rework_feedback import render_rework_feedback
from sqlmodel import Session
from tests.agent_rules_support import record_tool_call
from tests.test_external_harness_parallel_stage import (
    PLAN_STAGE,
    _checkout,
    _report,
    _stage_status,
    ticket_fixture,  # noqa: F401 — the fixture this file's tests ask for
)
from tests.test_run_rule_check_settlement import turn_on

TOOL = "loregarden_find_code"


def _all_pass_but_one_breaks(
    session: Session, ticket: Ticket, on_break: RuleBreakAction
) -> tuple[OrchestrationRun, list[AgentRun]]:
    turn_on(session, TOOL, kind=RuleCheckKind.REQUIRED_TOOL, on_break=on_break, slug="planner")
    orch_run, first = _checkout(session, ticket)
    runs = [session.get(AgentRun, r.agent_run_id) for r in first.runs]
    for run in runs[:2]:
        record_tool_call(session, run, f"mcp__loregarden__{TOOL}")
    for run in runs:
        finish_external_stage(session, run, transcript=_report("pass"))
    session.expire_all()
    return orch_run, runs


def test_only_the_lane_that_broke_the_rule_runs_again(db_session: Session, ticket: Ticket):
    orch_run, runs = _all_pass_but_one_breaks(db_session, ticket, RuleBreakAction.SEND_BACK)

    db_session.refresh(ticket)
    assert _stage_status(db_session, ticket) is StageStatus.PENDING, ticket.blocking_issues
    assert TOOL in render_rework_feedback(db_session, ticket, PLAN_STAGE)
    # The driver's loop comes round to it instead of reading it as stopped.
    assert BuiltinOrchestrator(db_session)._stage_wants_another_attempt(ticket, PLAN_STAGE)

    again = begin_external_stage(db_session, orch_run, stage_key=PLAN_STAGE)
    assert [r.skill_name for r in again.runs] == [runs[2].skill_name]

    rerun = db_session.get(AgentRun, again.runs[0].agent_run_id)
    record_tool_call(db_session, rerun, f"mcp__loregarden__{TOOL}")
    finish_external_stage(db_session, rerun, transcript=_report("pass"))
    db_session.expire_all()
    assert _stage_status(db_session, ticket) is StageStatus.DONE


def test_a_lane_whose_check_asks_stops_the_stage_for_a_person(db_session: Session, ticket: Ticket):
    _all_pass_but_one_breaks(db_session, ticket, RuleBreakAction.ASK)
    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert _stage_status(db_session, ticket) is not StageStatus.DONE
    assert pauses_on_uncharged_rounds(db_session) == []


def test_a_lane_whose_check_only_records_passes(db_session: Session, ticket: Ticket):
    _, runs = _all_pass_but_one_breaks(db_session, ticket, RuleBreakAction.RECORD)
    assert _stage_status(db_session, ticket) is StageStatus.DONE
    assert not db_session.get(AgentRunRuleChecks, runs[2].id).sent_back


def _lanes_over_one_file(session: Session, ticket: Ticket, *changed: list[str] | None) -> None:
    turn_on(session, "fixtures/", slug="planner")
    _, first = _checkout(session, ticket)
    for lane, paths in zip(first.runs, changed, strict=True):
        run = session.get(AgentRun, lane.agent_run_id)
        finish_external_stage(session, run, transcript=_report("pass"), changed_paths=paths)
    session.expire_all()


def test_a_file_every_lane_leaves_to_another_is_still_a_break(db_session: Session, ticket: Ticket):
    """Changed from a shell in a shared checkout: in each lane's record, in no lane's edits."""
    shared = ["fixtures/a.json"]
    _lanes_over_one_file(db_session, ticket, shared, shared, shared)
    assert _stage_status(db_session, ticket) is StageStatus.PENDING
    assert "fixtures/a.json" in render_rework_feedback(db_session, ticket, PLAN_STAGE)


def test_a_lane_that_says_it_changed_nothing_is_judged_by_that(db_session: Session, ticket: Ticket):
    _lanes_over_one_file(db_session, ticket, [], [], [])
    assert _stage_status(db_session, ticket) is StageStatus.DONE


def test_a_lane_that_says_nothing_of_its_changes_waits_for_a_person(
    db_session: Session, ticket: Ticket
):
    _lanes_over_one_file(db_session, ticket, [], [], None)
    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
