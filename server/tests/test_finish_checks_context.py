"""An agent that writes code is shown the checks that run once it has reported."""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.agents import finish_checks_context as adapter
from loregarden.models.domain import AgentRun, WorkflowStageDef
from loregarden.services.orchestration_profile import (
    GatesConfig,
    OrchestrationProfile,
    ProfileUnreadableError,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from tests.factories import make_workspace_ticket

STAGES = [
    WorkflowStageDef(
        key="implement", name="Implement", order=1, gate_commands=["stage {to_stage}"]
    ),
    WorkflowStageDef(key="verify", name="Verify", order=2),
]


def _build(session, monkeypatch, agent_id: str, *, enabled: bool = True) -> str:
    ticket = make_workspace_ticket(session, "finish-checks")
    profile = OrchestrationProfile(
        slug="p",
        name="p",
        gates=GatesConfig(enabled=enabled, commands=["lint {workspace_root} {from_stage}", " "]),
    )
    monkeypatch.setattr(adapter, "resolve_orchestration_profile", lambda _: profile)
    return _block(session, ticket, agent_id)


def _block(session, ticket, agent_id: str) -> str:
    run = AgentRun(
        run_code="r",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key="implement",
    )
    return adapter.build_finish_checks_context(
        session, ticket, workspace_for_ticket(session, ticket), Path("/tree"), run, STAGES
    )


@pytest.mark.parametrize("agent_id", ["fullstack_implementer", "backend_implementer", "debugger"])
def test_it_lists_the_hook_and_the_commands_the_gate_runs(db_session, monkeypatch, agent_id):
    body = _build(db_session, monkeypatch, agent_id)
    assert "git hook run --ignore-missing pre-commit" in body
    assert [line for line in body.splitlines() if line.startswith("   - ")] == [
        "   - `lint /tree implement`",
        "   - `stage verify`",
    ]


@pytest.mark.parametrize("agent_id", ["verifier", "static_qa", "planner"])
def test_an_agent_that_writes_no_code_gets_no_block(db_session, monkeypatch, agent_id):
    assert _build(db_session, monkeypatch, agent_id) == ""


def test_disabled_gates_leave_only_the_hook(db_session, monkeypatch):
    body = _build(db_session, monkeypatch, "backend_implementer", enabled=False)
    assert "pre-commit" in body
    assert "The stage's gate" not in body


def test_an_unreadable_profile_is_said_not_shown_as_no_checks(db_session, monkeypatch, caplog):
    ticket = make_workspace_ticket(db_session, "finish-checks-broken")

    def broken(_):
        raise ProfileUnreadableError("p.yaml", "bad yaml")

    monkeypatch.setattr(adapter, "resolve_orchestration_profile", broken)
    body = _block(db_session, ticket, "backend_implementer")
    assert "could not be read" in body
    assert "profile unreadable" in caplog.text
