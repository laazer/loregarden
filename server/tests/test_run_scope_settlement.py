"""A stage run that changed another implementer's files hands the stage to that implementer.

Every test drives the real stage path: the orchestrator dispatches the stage, and
a shell script standing in for the agent writes files the way Bash does, so no
Edit call or permission request exists for anything to check.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.models.domain import (
    StageStatus,
    TicketState,
)
from loregarden.services.orchestration import ApprovalService
from loregarden.services.rework_cap_checks import pauses_on_uncharged_rounds
from loregarden.services.rework_feedback import MAX_REWORK_REROUTES, render_rework_feedback
from sqlmodel import Session
from tests.implement_stage_support import (
    implement_stage,
    implement_status,
    pause_cards,
    run_stage,
    staged_ticket,
    stub_agents,
)

BACKEND = "backend_implementer"
FRONTEND = "frontend_implementer"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="agents")
def agents_fixture(tmp_path: Path, monkeypatch):
    return stub_agents(tmp_path, monkeypatch)


def test_a_write_through_bash_hands_the_stage_to_the_files_owner(session, tmp_path, agents):
    ticket, orch_run = staged_ticket(
        session, tmp_path, implement_stage(BACKEND, FRONTEND), trees=("server", "client")
    )
    agents(BACKEND, "server/a.py", "client/a.tsx")
    agents(FRONTEND, "client/a.tsx")

    first = run_stage(session, ticket, orch_run)
    assert first.agent_id == BACKEND
    assert implement_status(session, ticket) is StageStatus.PENDING
    told = render_rework_feedback(session, ticket, "implement")
    assert "client/a.tsx" in told
    assert "server/a.py" not in told

    second = run_stage(session, ticket, orch_run)
    assert second.agent_id == FRONTEND
    # Only its own change counts: the backend's files were committed before it ran.
    assert json.loads(second.changed_paths_json) == ["client/a.tsx"]
    assert ticket.scope_reroute_agent == ""
    assert implement_status(session, ticket) is StageStatus.DONE


@pytest.mark.parametrize(
    ("trees", "written"),
    [
        (("server", "client"), "server/a.py"),
        (("server", "client"), "docs/a.txt"),
        (("server", "client"), "client/src/test/fixtures/prod-shape/a.json"),
        # No `server/`: the implementers are not split that way here.
        (("python", "client"), "client/a.tsx"),
    ],
)
def test_a_run_that_crossed_nothing_passes(session, tmp_path, agents, trees, written):
    ticket, orch_run = staged_ticket(
        session, tmp_path, implement_stage(BACKEND, FRONTEND), trees=trees
    )
    agents(BACKEND, written)
    run = run_stage(session, ticket, orch_run)
    assert json.loads(run.changed_paths_json) == [written]
    assert implement_status(session, ticket) is StageStatus.DONE


def test_two_implementers_who_keep_crossing_are_stopped_for_a_person(session, tmp_path, agents):
    """Each hand-off moves the tree, so the rework budget alone would never charge one."""
    ticket, orch_run = staged_ticket(
        session, tmp_path, implement_stage(BACKEND, FRONTEND), trees=("server", "client")
    )
    agents(BACKEND, "client/a.tsx")
    agents(FRONTEND, "server/a.py")
    for _ in range(MAX_REWORK_REROUTES):
        run_stage(session, ticket, orch_run)
        assert ticket.state is not TicketState.BLOCKED
    run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.scope_reroute_agent == ""
    (card,) = pause_cards(session, ticket)
    assert pauses_on_uncharged_rounds(session) == []

    # The card promises the budget back, so the next crossing is a hand-off again.
    ApprovalService(session).resolve(card.id, approved=False, response_text="Try once more.")
    session.refresh(ticket)
    run_stage(session, ticket, orch_run)
    assert ticket.state is not TicketState.BLOCKED
    assert ticket.scope_reroute_agent != ""


def test_a_stage_that_cannot_run_the_owner_asks_a_person(session, tmp_path, agents):
    ticket, orch_run = staged_ticket(
        session, tmp_path, implement_stage(BACKEND), trees=("server", "client")
    )
    agents(BACKEND, "client/a.tsx")
    run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert FRONTEND in ticket.blocking_issues
    assert len(pause_cards(session, ticket)) == 1
    # Not a defect: the pause rests on the crossing, not on charged rounds.
    assert pauses_on_uncharged_rounds(session) == []
