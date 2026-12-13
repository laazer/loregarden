"""A provider usage limit with a stated reset parks the stage and resumes it then.

lg-tickets-reach-2983. The single-stage path has parked since 2026-10-14; a
parallel lane killed by the same limit took the generic transient route, which
offers a repair turn against the exhausted quota and then waits for a person.
And blob-rust-terrain-112, blocked before the marker existed, sat blocked for two
months. These tests prove the parse, the park on every writer, the resume, what
the operator reads, the no-reset case, and the invariant that repairs the old
block.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    ParallelAgentSpec,
    RunStatus,
    StageReportStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
    utcnow,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.parallel_stage import ParallelMemberResult, member_result
from loregarden.services.parked_stage_resume import resume_usage_limit_waits
from loregarden.services.rework_feedback import rework_reroute_count
from loregarden.services.runs import run_provider_recovery
from loregarden.services.runs.run_completion import advance_stage_after_run
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.usage_limit_invariant import (
    USAGE_LIMIT_BLOCKS_ARE_PARKED,
    park_unparked_usage_limit_blocks,
    unparked_usage_limit_blocks,
)
from loregarden.services.usage_limit_wait import pending_usage_limit_waits, read_wait
from loregarden.services.usage_limits import UsageLimit, run_usage_limit
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session
from tests.test_visual_qa_lane_holds import _reconcile_review

#: blob-rust-terrain-112's stderr, verbatim.
WEEKLY = (
    "ActionRequiredError: Weekly usage limit reached. It resets in 6 days. Buy credits to "
    "keep going now, or upgrade your plan for more weekly usage."
)
#: A refusal that names no reset.
NO_RESET = "Error: usage limit reached for this workspace. Contact your admin."
SCHEDULE = "loregarden.services.parked_stage_resume.schedule_interrupted_resumes"
REVIEW = "review"

STAGES = [
    WorkflowStageDef(key="implement", name="Implement", order=1, agent_id="backend_implementer"),
    WorkflowStageDef(
        key=REVIEW,
        name="Code Review",
        order=2,
        stage_type="parallel",
        agent_id="architecture_reviewer",
        parallel_agents=[
            ParallelAgentSpec(agent_id="architecture_reviewer"),
            ParallelAgentSpec(agent_id="static_qa"),
        ],
    ),
    WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
]


# ---- the parse -------------------------------------------------------------------


def test_the_reset_is_read_from_the_providers_own_words_and_anchored_at_the_run():
    ended = datetime(2026, 9, 29, 6, 50, tzinfo=timezone.utc)

    limit = run_usage_limit(RunStatus.FAILED, "", WEEKLY, now=ended)

    assert limit is not None
    assert limit.reset_at == ended + timedelta(days=6)
    assert limit.reset_text == "in 6 days"


def test_a_lane_judged_again_later_keeps_the_reset_it_had():
    """`member_result` runs on every reconcile; the reset must not move with it."""
    ended = datetime(2026, 9, 29, 6, 50)

    result = member_result(
        "static_qa",
        status=RunStatus.FAILED,
        stdout="",
        stderr=WEEKLY,
        run_id="run-1",
        finished_at=ended,
    )

    assert result.usage_limit is not None
    assert result.usage_limit.reset_at == ended.replace(tzinfo=timezone.utc) + timedelta(days=6)
    assert result.transient
    assert result.run_id == "run-1"


# ---- a parallel stage -----------------------------------------------------------


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    template = WorkflowTemplate(
        slug=f"ul-{uuid4()}",
        name="Ul",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json=json.dumps(
            [
                {"from": "implement", "to": REVIEW, "when": "pass"},
                {"from": REVIEW, "to": "done", "when": "pass"},
            ]
        ),
    )
    db_session.add(template)
    db_session.commit()
    workspace = Workspace(
        slug=f"ul-{uuid4().hex[:8]}",
        name="Ul",
        repo_path=str(tmp_path),
        workflow_template_id=template.id,
    )
    db_session.add(workspace)
    db_session.commit()
    ticket = Ticket(
        external_id=f"ul-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="A ticket",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=REVIEW,
        workflow_stage_status=StageStatus.RUNNING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=REVIEW,
            stages_json=initial_stages_json(STAGES),
        )
    )
    db_session.commit()
    return ticket


def _limited_lane(reset_in: timedelta | None) -> ParallelMemberResult:
    limit = UsageLimit(
        provider="claude",
        reset_at=(utcnow().replace(tzinfo=timezone.utc) + reset_in) if reset_in else None,
        reset_text="in 2 hours" if reset_in else "",
        quote=WEEKLY if reset_in else NO_RESET,
    )
    return ParallelMemberResult(
        agent_id="static_qa",
        failure=f"static_qa: {WEEKLY if reset_in else NO_RESET}",
        transient=True,
        usage_limit=limit,
        run_id="run-static",
    )


def _passing_lane() -> ParallelMemberResult:
    return ParallelMemberResult(
        agent_id="architecture_reviewer",
        report=StageReport(
            status="pass", confidence=0.9, reroute_to_stage=None, reroute_context=""
        ),
    )


def _rejecting_lane() -> ParallelMemberResult:
    return ParallelMemberResult(
        agent_id="architecture_reviewer",
        failure="architecture_reviewer: the seam is in the wrong module",
        report=StageReport(
            status=StageReportStatus.NEEDS_REWORK.value,
            confidence=0.9,
            reroute_to_stage="implement",
            reroute_context="the seam is in the wrong module",
        ),
    )


def test_a_lane_killed_by_a_limit_parks_the_stage_until_it_resets(
    db_session: Session, ticket: Ticket
):
    ok, _ = _reconcile_review(
        db_session, ticket, [_passing_lane(), _limited_lane(timedelta(hours=2))]
    )

    assert ok is False
    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HARNESS
    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    [marker] = pending_usage_limit_waits(db_session)
    wait = read_wait(marker)
    assert wait is not None and wait.stage_key == REVIEW and wait.run_id == "run-static"
    # What the operator reads: the absolute resume time, and nothing to do.
    assert "resumes on its own at" in ticket.blocking_issues
    # No rework round was spent on a lane that never judged the work.
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_the_parked_stage_resumes_once_the_limit_has_reset(db_session: Session, ticket: Ticket):
    _reconcile_review(db_session, ticket, [_passing_lane(), _limited_lane(timedelta(hours=2))])

    with patch(SCHEDULE):
        assert resume_usage_limit_waits(db_session, now=utcnow()) == []
        resumed = resume_usage_limit_waits(db_session, now=utcnow() + timedelta(hours=3))

    assert resumed == [ticket.id]
    assert pending_usage_limit_waits(db_session) == []
    db_session.refresh(ticket)
    assert ticket.workflow_stage_status is not StageStatus.BLOCKED


def test_a_lane_limit_with_no_reset_stays_with_a_person_with_the_providers_words(
    db_session: Session, ticket: Ticket
):
    _reconcile_review(db_session, ticket, [_passing_lane(), _limited_lane(None)])

    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert pending_usage_limit_waits(db_session) == []
    assert "resumes on its own" not in ticket.blocking_issues
    assert "Contact your admin" in ticket.blocking_issues


def test_a_genuine_rejection_still_outranks_a_limited_lane(db_session: Session, ticket: Ticket):
    """The other lane judged the work; its feedback is the rework, not a pause."""
    _reconcile_review(db_session, ticket, [_rejecting_lane(), _limited_lane(timedelta(hours=2))])

    assert pending_usage_limit_waits(db_session) == []


# ---- every writer parks ----------------------------------------------------------


def _single_stage_block(session: Session, ticket: Ticket, limit: UsageLimit) -> None:
    run = OrchestrationService(session).start_run(ticket, stage_key="implement")
    run.status = RunStatus.FAILED
    session.add(run)
    session.commit()
    with patch.object(run_provider_recovery, "run_usage_limit", return_value=limit):
        advance_stage_after_run(
            OrchestrationService(session), ticket, run, None, RunStatus.FAILED, WEEKLY
        )


def _parallel_block(session: Session, ticket: Ticket, limit: UsageLimit) -> None:
    lane = replace(_limited_lane(timedelta(hours=2)), usage_limit=limit)
    _reconcile_review(session, ticket, [_passing_lane(), lane])


@pytest.mark.parametrize("writer", [_single_stage_block, _parallel_block], ids=["single", "lane"])
def test_every_writer_of_a_usage_limit_block_parks_the_stage(
    db_session: Session, ticket: Ticket, writer
):
    """Both places a usage-limit death becomes a block record the wait, and both
    tell the operator when it resumes. The invariant's detector finds neither."""
    limit = UsageLimit(
        provider="claude",
        reset_at=utcnow().replace(tzinfo=timezone.utc) + timedelta(hours=2),
        reset_text="in 2 hours",
        quote=WEEKLY,
    )
    if writer is _single_stage_block:
        ticket.workflow_stage_key = "implement"
        db_session.add(ticket)
        db_session.commit()

    writer(db_session, ticket, limit)

    db_session.refresh(ticket)
    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert len(pending_usage_limit_waits(db_session)) == 1
    assert "resumes on its own at" in ticket.blocking_issues
    assert unparked_usage_limit_blocks(db_session) == []


# ---- the invariant -----------------------------------------------------------------


@pytest.fixture(name="unparked")
def unparked_fixture(db_session: Session, ticket: Ticket) -> tuple[Ticket, AgentRun]:
    """blob-rust-terrain-112's shape: blocked HARNESS on a limit, no wait recorded."""
    ended = utcnow() - timedelta(days=67)
    run = AgentRun(
        run_code=f"run_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="test_breaker",
        stage_key=REVIEW,
        status=RunStatus.FAILED,
        stdout="",
        stderr=WEEKLY,
        finished_at=ended,
        created_at=ended - timedelta(minutes=20),
    )
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.HARNESS
    ticket.workflow_stage_status = StageStatus.BLOCKED
    ticket.blocking_issues = WEEKLY
    db_session.add(run)
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(run)
    return ticket, run


def test_the_invariant_finds_a_usage_limit_block_with_nothing_to_resume_it(
    db_session: Session, unparked
):
    ticket, run = unparked

    [violation] = unparked_usage_limit_blocks(db_session)

    assert violation.ticket_id == ticket.id
    assert violation.entered_at == run.finished_at
    assert "in 6 days" in violation.detail


def test_the_repair_parks_it_at_the_reset_the_run_was_given(db_session: Session, unparked):
    ticket, run = unparked

    assert (
        park_unparked_usage_limit_blocks(db_session, unparked_usage_limit_blocks(db_session)) == 1
    )

    [marker] = pending_usage_limit_waits(db_session)
    wait = read_wait(marker)
    assert wait is not None and wait.run_id == run.id and wait.stage_key == REVIEW
    assert wait.reset_at.replace(tzinfo=None) == run.finished_at + timedelta(days=6)
    assert unparked_usage_limit_blocks(db_session) == []
    # The reset passed long ago, so the next resume pass takes it.
    with patch(SCHEDULE):
        assert resume_usage_limit_waits(db_session) == [ticket.id]


def test_a_harness_block_that_is_not_a_usage_limit_is_left_alone(db_session: Session, unparked):
    _, run = unparked
    run.stderr = "fatal: unable to access the remote"
    db_session.add(run)
    db_session.commit()

    assert unparked_usage_limit_blocks(db_session) == []


def test_a_limit_that_names_no_reset_is_left_with_its_person(db_session: Session, unparked):
    _, run = unparked
    run.stderr = NO_RESET
    db_session.add(run)
    db_session.commit()

    assert unparked_usage_limit_blocks(db_session) == []


def test_the_invariant_is_registered():
    from loregarden.services.invariant_registry import INVARIANTS

    assert USAGE_LIMIT_BLOCKS_ARE_PARKED in INVARIANTS


#: Cursor's monthly-plan refusal, verbatim from lg-verdict-outcome-137.
CURSOR_MONTHLY = (
    "ActionRequiredError: You've hit your usage limit You've saved $474 on API model usage "
    "this month with Pro. Switch to a different model or set a Spend Limit to continue with "
    "Auto. Your usage limits will reset when your monthly cycle ends on 11/20/2026."
)


def test_a_monthly_cycle_reset_resolves_to_when_the_day_has_ended_everywhere():
    """Six tickets were blocked on this wording with no reset read from it."""
    limit = run_usage_limit(
        RunStatus.FAILED, "", CURSOR_MONTHLY, now=datetime(2026, 10, 28, tzinfo=timezone.utc)
    )

    assert limit is not None
    assert limit.reset_at == datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
    assert limit.reset_text == "11/20/2026"


def test_a_date_that_is_not_a_calendar_date_names_no_reset():
    limit = run_usage_limit(
        RunStatus.FAILED, "", CURSOR_MONTHLY.replace("11/20/2026", "13/45/2026")
    )

    assert limit is not None
    assert limit.reset_at is None


def test_a_block_settled_as_something_other_than_harness_is_left_alone(
    db_session: Session, unparked
):
    """Both writers declare a usage limit HARNESS. A block on the same stage that
    now asks a person for a decision is theirs, whatever its last run printed."""
    ticket, _ = unparked
    ticket.block_kind = BlockKind.DECISION
    db_session.add(ticket)
    db_session.commit()

    assert unparked_usage_limit_blocks(db_session) == []
