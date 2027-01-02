"""A planner run again is handed its own plan, unless that plan is being replaced."""

from __future__ import annotations

import json

import pytest
from loregarden.agents.plan_context import SYNTHESIS_SKILL
from loregarden.models.domain import AgentRun, Artifact, ArtifactKind, RunStatus, Ticket
from loregarden.services import plan_recheck
from loregarden.services.plan_recheck import build_plan_recheck
from loregarden.services.seed import seed_database
from sqlmodel import Session
from tests.factories import make_workspace_ticket


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    seed_database(db_session)
    return make_workspace_ticket(db_session, "plan-recheck")


def _run(
    session: Session,
    ticket: Ticket,
    code: str,
    *,
    stage: str = "plan",
    skill: str = "planning",
    status: RunStatus = RunStatus.SUCCEEDED,
) -> AgentRun:
    run = AgentRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="planner",
        stage_key=stage,
        skill_name=skill,
        status=status,
    )
    session.add(run)
    session.commit()
    return run


def _planned(session: Session, ticket: Ticket, run: AgentRun, content: str | None = None) -> None:
    session.add(
        Artifact(
            ticket_id=ticket.id,
            run_id=run.id,
            kind=ArtifactKind.PLAN,
            title="Plan",
            content_json=content or json.dumps({"modules_touched": ["server/alpha.py"]}),
        )
    )
    session.commit()


def test_a_second_planner_checks_the_first_plan(db_session, ticket, monkeypatch):
    _planned(db_session, ticket, _run(db_session, ticket, "first"))
    monkeypatch.setattr(plan_recheck, "plan_outdated_by", lambda *_: "x-1 changed server/alpha.py")

    text = build_plan_recheck(db_session, ticket, _run(db_session, ticket, "second"))

    assert "server/alpha.py" in text and "do not start over" in text
    assert "Why it is being checked: x-1 changed server/alpha.py." in text


@pytest.mark.parametrize(
    "second",
    [
        {"skill": "another-lane"},
        {"skill": SYNTHESIS_SKILL},
        {"stage": "implement"},
    ],
    ids=["a-parallel-lane", "the-synthesizer", "not-a-planner"],
)
def test_a_run_that_is_not_the_same_planner_is_shown_nothing(db_session, ticket, second):
    _planned(db_session, ticket, _run(db_session, ticket, "first"))
    assert build_plan_recheck(db_session, ticket, _run(db_session, ticket, "b", **second)) == ""


def test_a_failed_planners_plan_is_not_offered(db_session, ticket):
    _planned(db_session, ticket, _run(db_session, ticket, "first", status=RunStatus.FAILED))
    assert build_plan_recheck(db_session, ticket, _run(db_session, ticket, "second")) == ""


def test_a_plan_a_person_sent_back_is_not_offered(db_session, ticket, monkeypatch):
    _planned(db_session, ticket, _run(db_session, ticket, "first"))
    monkeypatch.setattr(plan_recheck, "requeued_by_a_person_since", lambda *_: True)
    assert build_plan_recheck(db_session, ticket, _run(db_session, ticket, "second")) == ""


def test_an_unreadable_plan_is_logged_and_planned_from_scratch(db_session, ticket, caplog):
    _planned(db_session, ticket, _run(db_session, ticket, "first"), content="{not json")
    assert build_plan_recheck(db_session, ticket, _run(db_session, ticket, "second")) == ""
    assert "unreadable" in caplog.text
