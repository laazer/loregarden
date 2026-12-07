"""Invariant: no ticket holds a pending question and a pending decision for one choice.

The writers fold one into the other (`decision_fold`); this catches a pair
that got past them, such as a new writer of either kind that skips the fold.
Report-only: both rows are in the operator's inbox, either may be half-way to
an answer, and closing one on their behalf is a decision about their inbox
that is theirs to make.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    InvariantReentry,
    Ticket,
)
from loregarden.services.decision_fold import carries_question, option_labels, restates
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, select


def duplicated_question_decision_pairs(session: Session) -> list[Violation]:
    """One violation per pending stage-report decision restating a pending question.

    A blocking question (a decision carrying a question) is left out, as the
    writers leave it: two questions are told apart by their words.

    `entered_at` is the later row's `created_at`: the pair exists from then.
    """
    rows = session.exec(
        select(Approval, Ticket)
        .join(Ticket, col(Ticket.id) == Approval.ticket_id)
        .where(Approval.status == ApprovalStatus.PENDING)
        .where(
            col(Approval.kind).in_([ApprovalKind.OPERATOR_QUESTION, ApprovalKind.BLOCK_DECISION])
        )
    ).all()
    questions = [(a, t) for a, t in rows if a.kind is ApprovalKind.OPERATOR_QUESTION]
    decisions = [
        a for a, _ in rows if a.kind is ApprovalKind.BLOCK_DECISION and not carries_question(a)
    ]
    violations: list[Violation] = []
    for question, ticket in questions:
        labels = option_labels(question)
        for decision in decisions:
            if (
                decision.ticket_id != question.ticket_id
                or decision.stage_key != question.stage_key
                or not restates(labels, option_labels(decision))
            ):
                continue
            violations.append(
                Violation(
                    subject_id=decision.id,
                    ticket_id=ticket.id,
                    entered_at=max(question.created_at, decision.created_at),
                    detail=(
                        f"{ticket.external_id} on '{decision.stage_key}': operator question "
                        f"{question.id} and decision {decision.id} ask the same choice"
                    ),
                )
            )
    return violations


QUESTIONS_AND_DECISIONS_ARE_ONE_ITEM = Invariant(
    name="questions_and_decisions_are_one_item",
    ticket="lg-tickets-reach-2972",
    statement=(
        "no ticket holds a pending operator question and a pending decision offering the "
        "same options on the same stage"
    ),
    detect=duplicated_question_decision_pairs,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 6),
    prevented_by=(
        "server/tests/test_decision_fold.py::test_every_writer_of_either_kind_folds_into_the_other"
    ),
    unrepaired_action=(
        "Answer the decision (it requeues the stage) and ignore the question, or answer the "
        "question and ignore the decision if the stage need not run again"
    ),
)
