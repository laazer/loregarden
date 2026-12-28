"""A ticket parked on a person's gate spends no agent slot.

Read from this initiative on 2026-12-13: the TinkerCG plan had `max_parallel 7`
and `in_flight 7`, with 142 ready tickets and nothing starting. Five of the
seven were parked on a workflow gate waiting for the operator — no run, no
capacity, nothing to finish — and counting them against the cap idled the
whole plan behind five questions. They still hold their lane (picking one would
run it twice); they no longer hold a slot.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import AutopilotUpdate, StageStatus, Ticket
from loregarden.services.initiative_autopilot import (
    _plan_nodes,
    autopilot_view,
    run_autopilot,
    set_autopilot,
)
from sqlmodel import Session
from tests.test_initiative_graph import (  # noqa: F401 - fixtures are used by name
    NOW,
    _initiative,
    _item,
    _milestone,
    _queued,
    queue_fixture,
    workspaces_fixture,
)


def _park_on_a_gate(session: Session, ticket: Ticket) -> None:
    ticket.workflow_stage_status = StageStatus.AWAITING
    session.add(ticket)
    session.commit()


@pytest.fixture(name="plan")
def plan_fixture(db_session: Session, workspaces):
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "M", initiative)
    parked = _item(db_session, here, milestone, "awaiting-a-person", lane="a")
    _park_on_a_gate(db_session, parked)
    ready = [_item(db_session, here, milestone, f"ready-{i}", lane=f"r{i}") for i in range(2)]
    set_autopilot(
        db_session, initiative.id, AutopilotUpdate(enabled=True, max_parallel=2), actor="t"
    )
    return initiative, parked, ready


def test_a_gate_parked_ticket_does_not_spend_a_slot(db_session, workspaces, queue, plan):
    lanes, _ = queue
    initiative, parked, ready = plan

    queued = run_autopilot(db_session, initiative.id, now=NOW)

    assert queued == 2, "both ready tickets start: the parked one spends no agent"
    assert set(_queued(lanes)) == {ready[0].id, ready[1].id}
    assert parked.id not in _queued(lanes), "it is mid-workflow: starting it would run it twice"


def test_the_page_counts_running_work_not_the_questions(db_session, workspaces, queue, plan):
    initiative, _parked, _ready = plan

    ctx, stored = _plan_nodes(db_session, initiative.id)
    view = autopilot_view(db_session, ctx, stored)

    assert view.in_flight == 0, "nothing is running yet; the gate is a question, not a lane"
