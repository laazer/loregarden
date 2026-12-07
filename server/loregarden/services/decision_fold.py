"""One decision reaches the operator once: a question and its block are one row.

On blob-sprite-studio-226 an agent asked an operator question (5ef39f39) and,
37 seconds later, reported its stage `blocked` with kind `decision` and the
same two options (35d4956f). The operator got two cards for one choice and
answered both. A stage report's decision and an agent's question are the same
thing when they ask the same choice on the same stage, so the second writer
folds into the first instead of filing a second approval.

**Restates**, precisely: the same ticket, the same stage, both pending, one of
them a decision a stage report raised (no question of its own), and the same
set of option labels (stripped, order ignored, at least one). Two questions an
agent asked are still told apart by their words, as before: "Yes"/"No" is the
option set of many different questions. Measured on
the live database (30 days to 2026-12-05): the only such pair was the one
above, and its decision's text named the question's id; the two other pending
question/decision overlaps on one stage offered different options and were
different questions. Options are what the operator chooses between, so equal
options are one choice whatever the prose around them says.

Folding is the shape a blocking question already has (`operator_questions`):
a `BLOCK_DECISION` row carrying the question's annotation. So

- a decision raised over a pending question promotes that question's row to
  the decision (`fold_question_into_decision`), keeping its id, its default and
  its wording; answering it goes through `resolve_block_decision`, which
  requeues the blocked stage, and `settled_answer` reads the question's
  outcome from the same row;
- a question asked over a pending decision annotates that decision with the
  question (`fold_question_onto_decision`) and files nothing.

Imports nothing from `block_classification` or `operator_questions`, so both
can import it.
"""

from __future__ import annotations

import json
import logging

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    Ticket,
)
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: The key an operator question's annotation is stored under in `tool_input_json`.
QUESTION_ANNOTATION_KEY = "operator_question"


class _Option(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str = ""


class _Question(BaseModel):
    model_config = ConfigDict(extra="ignore")

    options: list[_Option] = []


class _Asked(BaseModel):
    model_config = ConfigDict(extra="ignore")

    questions: list[_Question] = []


def option_labels(approval: Approval) -> frozenset[str]:
    """The labels the operator chooses between on this row, as a set."""
    asked = _Asked.model_validate_json(approval.tool_input_json or "{}")
    if not asked.questions:
        return frozenset()
    return frozenset(o.label.strip() for o in asked.questions[0].options if o.label.strip())


def restates(options: frozenset[str], other: frozenset[str]) -> bool:
    """Whether two option sets are one choice. An empty set restates nothing."""
    return bool(options) and options == other


def _pending(
    session: Session, ticket: Ticket, stage_key: str, kind: ApprovalKind
) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id,
                Approval.stage_key == stage_key,
                Approval.kind == kind,
                Approval.status == ApprovalStatus.PENDING,
            )
        ).all()
    )


def pending_question_restated(
    session: Session, ticket: Ticket, stage_key: str, options: list[str]
) -> Approval | None:
    """The pending operator question on this stage offering exactly `options`."""
    wanted = frozenset(option.strip() for option in options if option.strip())
    for question in _pending(session, ticket, stage_key, ApprovalKind.OPERATOR_QUESTION):
        if restates(wanted, option_labels(question)):
            return question
    return None


def carries_question(approval: Approval) -> bool:
    """Whether the row is an agent's question (a blocking one, on a decision row)."""
    return QUESTION_ANNOTATION_KEY in json.loads(approval.tool_input_json or "{}")


def pending_decision_restated(
    session: Session, ticket: Ticket, stage_key: str, options: list[str]
) -> Approval | None:
    """The pending stage-report decision on this stage offering exactly `options`.

    A decision that is itself an agent's blocking question is not one: two
    questions are told apart by their words (`operator_questions`), since
    options such as "Yes"/"No" do not make two questions one.
    """
    wanted = frozenset(option.strip() for option in options if option.strip())
    for decision in _pending(session, ticket, stage_key, ApprovalKind.BLOCK_DECISION):
        if not carries_question(decision) and restates(wanted, option_labels(decision)):
            return decision
    return None


def _republish(session: Session, approval: Approval) -> None:
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=approval.workspace_id,
        ticket_id=approval.ticket_id,
        payload={"approval_id": approval.id, "stage_key": approval.stage_key},
    )


def fold_question_into_decision(session: Session, question: Approval, message: str) -> Approval:
    """Make the pending question the stage's decision, and return it.

    The row keeps its id, so an operator already reading it, or a relay naming
    it, answers the decision. The block's own words are added to `impact`,
    which is what the decision's history records as the question.
    """
    question.kind = ApprovalKind.BLOCK_DECISION
    question.level = "high"
    said = message.strip()
    if said and said not in question.impact:
        question.impact = f"{question.impact}\n\nThe stage then blocked on this choice: {said}"
    session.add(question)
    session.commit()
    session.refresh(question)
    logger.info(
        "Decision on '%s' folded into pending operator question %s",
        question.stage_key,
        question.id,
    )
    _republish(session, question)
    return question


def fold_question_onto_decision(
    session: Session, decision: Approval, annotation: dict[str, object], shown: str
) -> Approval:
    """Carry the question's default on the pending decision, filing no second row.

    `shown` is what the operator must read beside that default (where it
    writes, `question_default_scope`); it is added to the decision's own words.
    """
    payload = json.loads(decision.tool_input_json or "{}")
    payload[QUESTION_ANNOTATION_KEY] = annotation
    said = shown.strip()
    if said and said not in decision.impact:
        decision.impact = f"{decision.impact}\n\n{said}"
        for question in payload.get("questions", [])[:1]:
            question["question"] = f"{question.get('question', '')}\n\n{said}"
    decision.tool_input_json = json.dumps(payload)
    session.add(decision)
    session.commit()
    session.refresh(decision)
    logger.info(
        "Operator question on '%s' folded into pending decision %s",
        decision.stage_key,
        decision.id,
    )
    _republish(session, decision)
    return decision
