"""An answer that lands while the asking run still runs outranks that run's report.

blob-sprite-studio-194 (2026-12-08): the run asked a blocking question, the
operator answered ten seconds later (which requeued the stage), and the run's
own `blocked` report, settled eleven seconds after that, re-blocked the ticket
on the answered question with nothing open to unblock it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    OrchestrationRun,
    OrchestrationRunStatus,
    QuestionConfidence,
    QuestionReversibility,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.answered_question_blocks import (
    blocked_on_a_question_answered_mid_run,
    requeue_answered_blocks,
)
from loregarden.services.operator_questions import AskRequest, ask_operator
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.requeue import SupersededRunClaim
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, select

BRIEF, GENERATE, DONE = "brief", "generate", "done"
STAGES = [
    WorkflowStageDef(key=BRIEF, name="Brief", order=1, agent_id="planner"),
    WorkflowStageDef(key=GENERATE, name="Generate", order=2, agent_id="backend_implementer"),
    WorkflowStageDef(key=DONE, name="Done", order=3, terminal=True),
]
QUESTION = "Confirm this roster before any sprites are drawn?"
OPTIONS = ["Confirm roster", "Revise roster"]
BLOCKED_STDOUT = (
    "Narrative.\n<<<LOREGARDEN_STAGE_REPORT>>>\n"
    + json.dumps(
        {
            "status": "blocked",
            "confidence": 0.9,
            "blocked_kind": "decision",
            "reroute_context": "Awaiting the required operator confirmation; the question "
            "is in the operator inbox.",
        }
    )
    + "\n<<<END_STAGE_REPORT>>>\n"
)


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    workspace = Workspace(slug=f"race-{uuid4()}", name="Race", repo_path=str(tmp_path))
    db_session.add(workspace)
    db_session.commit()
    template = WorkflowTemplate(
        slug=f"race-tpl-{uuid4()}",
        name="Race",
        stages_json=json.dumps([s.model_dump(mode="json") for s in STAGES]),
        transitions_json=json.dumps(
            [
                {"from": BRIEF, "to": GENERATE, "when": "pass"},
                {"from": GENERATE, "to": DONE, "when": "pass"},
            ]
        ),
    )
    db_session.add(template)
    db_session.commit()
    ticket = Ticket(
        external_id=f"race-{uuid4()}",
        workspace_id=workspace.id,
        title="Sprite roster",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=BRIEF,
        workflow_stage_status=StageStatus.RUNNING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=BRIEF,
            stages_json=json.dumps(
                [
                    {
                        "key": s.key,
                        "status": (
                            StageStatus.RUNNING if s.key == BRIEF else StageStatus.PENDING
                        ).value,
                    }
                    for s in STAGES
                ]
            ),
        )
    )
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


@pytest.fixture(name="asking_run")
def asking_run_fixture(db_session: Session, ticket: Ticket) -> AgentRun:
    """The `brief` run in flight under a live orchestration, as run_be41a5 was."""
    orch = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:8]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        current_stage_key=BRIEF,
        status=OrchestrationRunStatus.RUNNING,
    )
    db_session.add(orch)
    db_session.commit()
    run = AgentRun(
        run_code=f"r_{uuid4().hex[:8]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="planner",
        stage_key=BRIEF,
        status=RunStatus.RUNNING,
        orchestration_run_id=orch.id,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def _ask_blocking(session: Session, ticket: Ticket, run: AgentRun) -> Approval:
    result = ask_operator(
        session,
        ticket,
        AskRequest(
            question=QUESTION,
            options=OPTIONS,
            default=OPTIONS[0],
            confidence=QuestionConfidence.LOW,
            reversibility=QuestionReversibility.COSTLY,
            affects=BRIEF,
            stage_key=BRIEF,
            run_id=run.id,
            blocking=True,
        ),
    )
    assert result.blocking and result.approval.kind is ApprovalKind.BLOCK_DECISION
    return result.approval


def _answer(session: Session, approval: Approval) -> None:
    text = json.loads(approval.tool_input_json)["questions"][0]["question"]
    with patch("loregarden.services.runs.run_service.schedule_orchestration"):
        ApprovalService(session).resolve(approval.id, approved=True, answers={text: OPTIONS[0]})


def _brief_status(session: Session, ticket: Ticket) -> StageStatus:
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    return parse_stage_map(instance, stages)[BRIEF]


def _open_items(session: Session, ticket: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.status == ApprovalStatus.PENDING
            )
        ).all()
    )


def _ask_answer_then_report_blocked(session: Session, ticket: Ticket, run: AgentRun) -> Approval:
    """The exact order: ask, answer (which requeues), then the asking run reports blocked."""
    question = _ask_blocking(session, ticket, run)
    _answer(session, question)
    session.refresh(ticket)
    assert _brief_status(session, ticket) is StageStatus.PENDING  # the answer's requeue
    OrchestrationService(session).complete_run(
        run, status=RunStatus.SUCCEEDED, stdout=BLOCKED_STDOUT
    )
    session.refresh(ticket)
    return question


def test_an_answer_during_the_asking_run_outranks_its_blocked_report(
    db_session, ticket, asking_run
):
    _ask_answer_then_report_blocked(db_session, ticket, asking_run)

    assert ticket.state is not TicketState.BLOCKED
    assert _brief_status(db_session, ticket) is StageStatus.PENDING
    assert not ticket.blocking_issues
    # The answered question is not filed again.
    assert _open_items(db_session, ticket) == []
    assert blocked_on_a_question_answered_mid_run(db_session) == []


def test_a_blocked_report_from_a_run_started_after_the_answer_still_blocks(
    db_session, ticket, asking_run
):
    """The guard is the requeue's cutoff, not a mute on every later block."""
    _ask_answer_then_report_blocked(db_session, ticket, asking_run)
    later = AgentRun(
        run_code=f"r_{uuid4().hex[:8]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="planner",
        stage_key=BRIEF,
        status=RunStatus.RUNNING,
        orchestration_run_id=asking_run.orchestration_run_id,
    )
    db_session.add(later)
    db_session.commit()

    OrchestrationService(db_session).complete_run(
        later, status=RunStatus.SUCCEEDED, stdout=BLOCKED_STDOUT
    )

    db_session.refresh(ticket)
    assert _brief_status(db_session, ticket) is StageStatus.BLOCKED


def _reblocked_the_pre_fix_way(session: Session, ticket: Ticket, run: AgentRun) -> Approval:
    """The state the race left before the guard: answered, requeued, then blocked."""
    question = _ask_blocking(session, ticket, run)
    _answer(session, question)
    session.refresh(ticket)
    session.refresh(run)
    run.status = RunStatus.SUCCEEDED
    run.finished_at = question.resolved_at + timedelta(seconds=11)
    ticket.state = TicketState.BLOCKED
    ticket.blocking_issues = "Awaiting the required operator confirmation"
    OrchestrationService(session).update_ticket_manual(
        ticket, UpdateTicketRequest(stage_key=BRIEF, stage_status=StageStatus.BLOCKED)
    )
    session.add_all([run, ticket])
    session.commit()
    session.refresh(ticket)
    return question


def test_the_invariant_finds_and_repairs_a_block_on_an_answered_question(
    db_session, ticket, asking_run
):
    question = _reblocked_the_pre_fix_way(db_session, ticket, asking_run)

    found = blocked_on_a_question_answered_mid_run(db_session)
    assert [v.ticket_id for v in found] == [ticket.id]
    assert question.id in found[0].detail

    with patch("loregarden.services.answered_question_blocks.resume_orchestration") as resume:
        assert requeue_answered_blocks(db_session, found) == 1
    resume.assert_called_once()
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert _brief_status(db_session, ticket) is StageStatus.PENDING
    assert blocked_on_a_question_answered_mid_run(db_session) == []


def test_a_block_with_an_open_question_is_not_a_violation(db_session, ticket, asking_run):
    _reblocked_the_pre_fix_way(db_session, ticket, asking_run)
    ask_operator(
        db_session,
        ticket,
        AskRequest(
            question="A second, still open question?",
            options=["Yes", "No"],
            default="Yes",
            confidence=QuestionConfidence.HIGH,
            reversibility=QuestionReversibility.EASY,
            affects=BRIEF,
            stage_key=BRIEF,
        ),
    )

    assert blocked_on_a_question_answered_mid_run(db_session) == []


def _tool(session: Session, name: str, arguments: dict) -> str:
    return execute_tool(session, name, normalize_tool_arguments(name, arguments))


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("loregarden_block_ticket", {"message": "Awaiting the operator's confirmation."}),
        ("loregarden_complete_stage", {"outcome": "reject", "findings": []}),
        ("loregarden_complete_stage", {"outcome": "pass", "findings": []}),
    ],
    ids=["block_ticket", "complete_stage-reject", "complete_stage-pass"],
)
def test_the_asking_runs_tool_claim_after_the_answer_is_refused(
    db_session, ticket, asking_run, tool, arguments
):
    """The tool-path twin: the run, still in flight, claims after the answer requeued it."""
    _ask_blocking(db_session, ticket, asking_run)
    _answer(db_session, _open_items(db_session, ticket)[0])

    with pytest.raises(SupersededRunClaim, match="requeued after run"):
        _tool(
            db_session,
            tool,
            {"run_id": asking_run.orchestration_run_id, "stage_key": BRIEF, **arguments},
        )

    db_session.refresh(ticket)
    assert ticket.state is not TicketState.BLOCKED
    assert _brief_status(db_session, ticket) is StageStatus.PENDING


def test_a_tool_block_from_a_run_started_after_the_answer_stands(db_session, ticket, asking_run):
    _ask_blocking(db_session, ticket, asking_run)
    _answer(db_session, _open_items(db_session, ticket)[0])
    asking_run.status = RunStatus.SUCCEEDED
    later = AgentRun(
        run_code=f"r_{uuid4().hex[:8]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="planner",
        stage_key=BRIEF,
        status=RunStatus.RUNNING,
        orchestration_run_id=asking_run.orchestration_run_id,
    )
    db_session.add_all([asking_run, later])
    db_session.commit()

    _tool(
        db_session,
        "loregarden_block_ticket",
        {
            "run_id": asking_run.orchestration_run_id,
            "stage_key": BRIEF,
            "message": "A new question needs the operator.",
        },
    )

    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
