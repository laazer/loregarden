"""What a person types at a gate reaches the agent that does the rework.

The note was kept only in `blocking_issues`, which starting the stage clears
before the prompt is built. These start the stage for real, then read the prompt.
"""

import pytest
from loregarden.agents.stage_context import build_orchestration_context
from loregarden.models.domain import ApprovalKind, Artifact, StageStatus, TicketState
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.rework_feedback import (
    MAX_REWORK_REROUTES,
    REWORK_FEEDBACK_KIND,
    record_reroute_exhausts_budget,
    rework_reroute_count,
)
from loregarden.services.stages.stage_attempt_stats import RetryCounter, cap_pressure
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import select
from tests.test_workflow_gate_reject_reroute import _setup_playtest_ticket

NOTE = "The weak-point marker is in the wrong place.\n\n" + "Move it to the top centre. " * 100


@pytest.fixture
def gate(db_session, monkeypatch):
    monkeypatch.setattr(ApprovalService, "_resume_orchestration", lambda self, ticket: None)
    return _setup_playtest_ticket(db_session)


def _prompt_after_starting(db_session, ticket, stages, stage_key):
    run = OrchestrationService(db_session).start_run(ticket, stage_key=stage_key)
    db_session.refresh(ticket)
    assert ticket.blocking_issues == ""
    stage = next(s for s in stages if s.key == stage_key)
    return build_orchestration_context(ticket=ticket, run=run, stage_def=stage, session=db_session)


def _rows(db_session, ticket):
    return db_session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id, Artifact.kind == REWORK_FEEDBACK_KIND
        )
    ).all()


@pytest.mark.parametrize(
    ("approved", "said"),
    [
        (False, "A person rejected 'playtest': "),
        (True, "'playtest' gate approved with rework: "),
    ],
)
@pytest.mark.parametrize("stage_key", ["implement", "test-design"])
def test_the_whole_note_is_in_the_prompt_of_the_stage_it_went_back_to(
    db_session, gate, approved, said, stage_key
):
    ticket, _, stages, approval = gate
    ApprovalService(db_session).resolve(
        approval.id, approved=approved, response_text=NOTE, route_to_stage_key=stage_key
    )

    assert said + NOTE.strip() in _prompt_after_starting(db_session, ticket, stages, stage_key)


def test_a_rework_pause_note_is_in_the_prompt(db_session, gate):
    ticket, instance, stages, approval = gate
    set_stage_status(ticket, instance, stages, "playtest", StageStatus.BLOCKED)
    approval.kind = ApprovalKind.REWORK_PAUSE
    db_session.add_all([ticket, instance, approval])
    db_session.commit()

    ApprovalService(db_session).resolve(approval.id, approved=False, response_text="finish AC5")

    db_session.refresh(ticket)
    assert ticket.state is TicketState.PARKED
    assert "finish AC5" in _prompt_after_starting(db_session, ticket, stages, "implement")


def test_a_rejection_with_no_note_records_no_round(db_session, gate):
    ticket, _, _, approval = gate
    ApprovalService(db_session).resolve(approval.id, approved=False)
    assert _rows(db_session, ticket) == []


def test_a_persons_note_does_not_spend_the_agents_rework_budget(db_session, gate):
    ticket, _, _, approval = gate
    for index in range(MAX_REWORK_REROUTES - 1):
        record_reroute_exhausts_budget(
            db_session,
            ticket,
            target_stage="implement",
            from_stage="verify",
            context=f"finding {index}",
        )

    ApprovalService(db_session).resolve(approval.id, approved=False, response_text="and this")

    assert len(_rows(db_session, ticket)) == MAX_REWORK_REROUTES
    assert rework_reroute_count(db_session, ticket, "implement") == MAX_REWORK_REROUTES - 1
    pressure = cap_pressure(
        db_session,
        name="rework",
        cap=MAX_REWORK_REROUTES,
        counter=RetryCounter.REWORK,
        workspace_id=ticket.workspace_id,
    )
    assert pressure.worst_observed == MAX_REWORK_REROUTES - 1
