"""One decision reaches the operator once (lg-tickets-reach-2972).

On blob-sprite-studio-226 an operator question and a block decision asked the
same choice with the same options 37 seconds apart, and the operator answered
both. Whichever is filed second folds into the first, and answering the one
row resolves the question and the block.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    QuestionConfidence,
    QuestionReversibility,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.block_classification import raise_decision
from loregarden.services.decision_fold_invariant import duplicated_question_decision_pairs
from loregarden.services.operator_questions import (
    AskRequest,
    ask_operator,
    settled_answer,
    ticket_questions,
)
from loregarden.services.orchestration import ApprovalService
from sqlmodel import Session, select

BRIEF, GENERATE, DONE = "brief", "generate", "done"
STAGES = [
    WorkflowStageDef(key=BRIEF, name="Brief", order=1, agent_id="planner"),
    WorkflowStageDef(key=GENERATE, name="Generate", order=2, agent_id="backend_implementer"),
    WorkflowStageDef(key=DONE, name="Done", order=3, terminal=True),
]
QUESTION = "Which canonical direction should the batch use?"
OPTIONS = ["Approve formal suit", "Use office shirt"]
BLOCK_MESSAGE = "The brief is recorded; the operator question must be answered before generate."


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    workspace = Workspace(slug=f"fold-{uuid4()}", name="Fold", repo_path=str(tmp_path))
    db_session.add(workspace)
    db_session.commit()
    template = WorkflowTemplate(
        slug=f"fold-tpl-{uuid4()}",
        name="Fold",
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
        external_id=f"fold-{uuid4()}",
        workspace_id=workspace.id,
        title="Mr. Milkshake canonical",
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
                [{"key": s.key, "status": StageStatus.PENDING.value} for s in STAGES]
            ),
        )
    )
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def _ask(session: Session, ticket: Ticket, **overrides):
    fields = {
        "question": QUESTION,
        "options": OPTIONS,
        "default": OPTIONS[0],
        # High confidence, easy to undo, affects its own stage: the floor lets it
        # carry on, so it is filed as an inbox question, not a decision.
        "confidence": QuestionConfidence.HIGH,
        "reversibility": QuestionReversibility.EASY,
        "affects": BRIEF,
        "stage_key": BRIEF,
    }
    fields.update(overrides)
    return ask_operator(session, ticket, AskRequest(**fields))


def _decide(session: Session, ticket: Ticket, options: list[str] | None = None, stage=BRIEF):
    """The decision a stage's `blocked` report raises (`record_block` → here)."""
    return raise_decision(
        session,
        ticket,
        stage_key=stage,
        message=BLOCK_MESSAGE,
        options=list(OPTIONS if options is None else options),
    )


def _pending(session: Session, ticket: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.status == ApprovalStatus.PENDING
            )
        ).all()
    )


def _question_then_decision(session: Session, ticket: Ticket) -> Approval:
    asked = _ask(session, ticket)
    assert asked.approval.kind is ApprovalKind.OPERATOR_QUESTION
    return _decide(session, ticket)


def _decision_then_question(session: Session, ticket: Ticket) -> Approval:
    _decide(session, ticket)
    result = _ask(session, ticket)
    assert result.folded and result.blocking
    assert "folded" in result.next_step
    return result.approval


ORDERS = {
    "question_then_decision": _question_then_decision,
    "decision_then_question": _decision_then_question,
}

#: Every place a row of either kind is constructed. A new one must fold, or
#: the pair this ticket removed comes back through it.
KNOWN_WRITERS = {
    # decision_fold.py turns a pending question into the decision: the fold itself.
    ApprovalKind.BLOCK_DECISION: {
        "services/block_classification.py",
        "services/decision_fold.py",
    },
    ApprovalKind.OPERATOR_QUESTION: {"services/operator_questions.py"},
}


def _writers(kind: ApprovalKind) -> set[str]:
    root = Path(__file__).resolve().parents[1] / "loregarden"
    pattern = re.compile(rf"kind\s*=\s*ApprovalKind\.{kind.name}\b")
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    }


@pytest.mark.parametrize("order", list(ORDERS))
def test_every_writer_of_either_kind_folds_into_the_other(db_session, ticket, order):
    for kind, known in KNOWN_WRITERS.items():
        assert _writers(kind) == known, f"a new {kind.value} writer must fold (decision_fold)"

    item = ORDERS[order](db_session, ticket)

    pending = _pending(db_session, ticket)
    assert [row.id for row in pending] == [item.id]
    assert item.kind is ApprovalKind.BLOCK_DECISION, "the one item is the stage's decision"
    assert [row.id for row in ticket_questions(db_session, ticket)] == [item.id], (
        "and it is still the agent's question, with its default"
    )
    assert json.loads(item.tool_input_json)["operator_question"]["default"] == OPTIONS[0]
    assert duplicated_question_decision_pairs(db_session) == []


def test_the_folded_question_keeps_its_id_and_says_why_the_stage_blocked(db_session, ticket):
    question = _ask(db_session, ticket).approval
    decision = _decide(db_session, ticket)

    assert decision.id == question.id
    assert BLOCK_MESSAGE in decision.impact
    # The blocked report filed again finds it open and files nothing more.
    assert _decide(db_session, ticket).id == question.id
    assert len(_pending(db_session, ticket)) == 1


@pytest.mark.parametrize("order", list(ORDERS))
def test_answering_the_one_item_resolves_the_question_and_the_block(db_session, ticket, order):
    item = ORDERS[order](db_session, ticket)
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.DECISION
    ticket.blocking_issues = BLOCK_MESSAGE
    db_session.add(ticket)
    db_session.commit()

    text = json.loads(item.tool_input_json)["questions"][0]["question"]
    with patch("loregarden.services.runs.run_service.schedule_orchestration"):
        ApprovalService(db_session).resolve(item.id, approved=True, answers={text: OPTIONS[1]})

    db_session.refresh(item)
    db_session.refresh(ticket)
    assert item.status is ApprovalStatus.APPROVED
    assert _pending(db_session, ticket) == []
    # The block: the stage was requeued with the answer.
    assert ticket.state is TicketState.IN_PROGRESS
    assert ticket.workflow_stage_key == BRIEF
    # The question: its outcome reads back from the same row.
    assert settled_answer(item) == ("overridden", OPTIONS[1])


def test_option_order_does_not_make_a_different_choice(db_session, ticket):
    _ask(db_session, ticket)
    _decide(db_session, ticket, options=list(reversed(OPTIONS)))

    assert len(_pending(db_session, ticket)) == 1


@pytest.mark.parametrize(
    ("options", "stage"),
    [
        (["Approve formal suit", "Something else entirely"], BRIEF),
        ([*OPTIONS, "A third way"], BRIEF),
        ([], BRIEF),
        (OPTIONS, GENERATE),
    ],
    ids=["other-options", "superset", "no-options", "other-stage"],
)
def test_a_different_choice_or_stage_is_its_own_item(db_session, ticket, options, stage):
    question = _ask(db_session, ticket).approval
    decision = _decide(db_session, ticket, options=options, stage=stage)

    assert decision.id != question.id
    db_session.refresh(question)
    assert question.kind is ApprovalKind.OPERATOR_QUESTION
    assert len(_pending(db_session, ticket)) == 2


@pytest.mark.parametrize("blocking_first", [False, True], ids=["assumed-first", "blocking-first"])
def test_two_questions_with_the_same_options_are_told_apart_by_their_words(
    db_session, ticket, blocking_first
):
    """Only a stage report's decision folds: "Yes"/"No" is many questions' options."""
    blocking = {"question": "Drop the column?", "confidence": QuestionConfidence.LOW}
    first, second = ({}, blocking) if not blocking_first else (blocking, {})
    one = _ask(db_session, ticket, **first).approval
    two = _ask(db_session, ticket, **second).approval

    assert one.id != two.id
    assert len(_pending(db_session, ticket)) == 2
    assert duplicated_question_decision_pairs(db_session) == []


def test_the_invariant_reports_a_pair_that_got_past_the_writers(db_session, ticket):
    question = _ask(db_session, ticket).approval
    # A writer that skips the fold: the shape blob-sprite-studio-226 had.
    stray = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.BLOCK_DECISION,
        title="Decision needed",
        stage_key=BRIEF,
        tool_input_json=json.dumps(
            {"questions": [{"question": BLOCK_MESSAGE, "options": [{"label": o} for o in OPTIONS]}]}
        ),
        status=ApprovalStatus.PENDING,
    )
    db_session.add(stray)
    db_session.commit()

    found = duplicated_question_decision_pairs(db_session)

    assert [(v.subject_id, v.ticket_id) for v in found] == [(stray.id, ticket.id)]
    assert question.id in found[0].detail
