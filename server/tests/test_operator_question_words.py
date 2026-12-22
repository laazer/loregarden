"""An operator's own words reach the agent, and an override confirms none of the guess.

blob-sprite-studio-190: "Reject — regenerate canonical (say what is wrong)" could
only be sent bare, so the agent guessed three defects. The operator then picked
"Also wrong: proportions/size", and all three guesses stuck, long sleeves among
them, though nobody had asked for long sleeves.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    QuestionConfidence,
)
from loregarden.services.block_classification import with_operator_words
from loregarden.services.operator_questions import (
    OVERRIDE_CONFIRMS_NOTHING,
    ask_operator,
    question_meta,
    settled_answer,
)
from loregarden.services.orchestration import ApprovalService
from loregarden.services.rework_feedback import render_rework_feedback
from sqlmodel import Session, select
from tests.test_operator_questions import (  # noqa: F401 - ticket_fixture is the fixture
    IMPLEMENT,
    QUESTION,
    _request,
    ticket_fixture,
)

APPROVE = "Approve v0002"
REJECT = "Reject — regenerate canonical (say what is wrong)"
WORDS = "the sleeves should be short; nothing else is wrong"


def _ask(session: Session, ticket, **overrides) -> Approval:
    fields = {"options": [APPROVE, REJECT], "default": APPROVE, "needs_words": (REJECT,)}
    fields.update(overrides)
    return ask_operator(session, ticket, _request(**fields)).approval


def _stored_question(asked: Approval) -> str:
    """The key an answer goes under; a blocking question's text carries its default too."""
    return json.loads(asked.tool_input_json)["questions"][0]["question"]


def _resolve(session: Session, asked: Approval, *, words: str = "") -> None:
    with patch("loregarden.services.runs.run_service.schedule_orchestration"):
        ApprovalService(session).resolve(
            asked.id, approved=True, answers={_stored_question(asked): REJECT}, response_text=words
        )


def test_an_option_that_needs_words_is_refused_without_them(db_session, ticket):
    asked = _ask(db_session, ticket)
    assert question_meta(asked).needs_words == [REJECT]

    with pytest.raises(ValueError, match="needs your own words"):
        _resolve(db_session, asked)

    db_session.refresh(asked)
    assert asked.status is ApprovalStatus.PENDING


def test_the_words_go_with_the_pick_and_the_override_confirms_none_of_the_guess(db_session, ticket):
    asked = _ask(db_session, ticket)

    _resolve(db_session, asked, words=WORDS)

    db_session.refresh(asked)
    outcome, answer = settled_answer(asked)
    assert outcome == "overridden"
    assert REJECT in answer and WORDS in answer
    feedback = render_rework_feedback(db_session, ticket, IMPLEMENT)
    assert WORDS in feedback
    assert OVERRIDE_CONFIRMS_NOTHING in feedback


def test_words_beside_the_default_are_delivered_as_an_override(db_session, ticket):
    asked = _ask(db_session, ticket)

    with patch("loregarden.services.runs.run_service.schedule_orchestration"):
        ApprovalService(db_session).resolve(
            asked.id, approved=True, answers={QUESTION: APPROVE}, response_text="and silver buckle"
        )

    db_session.refresh(asked)
    outcome, answer = settled_answer(asked)
    assert outcome == "overridden" and "and silver buckle" in answer


def test_a_blocking_question_keeps_the_words_on_its_decision(db_session, ticket):
    asked = _ask(db_session, ticket, confidence=QuestionConfidence.LOW)
    assert asked.kind is ApprovalKind.BLOCK_DECISION

    with pytest.raises(ValueError, match="needs your own words"):
        _resolve(db_session, asked)
    _resolve(db_session, asked, words=WORDS)

    decision = db_session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id,
            Artifact.kind == ArtifactKind.CONTEXT,
            Artifact.title == f"Decision — {IMPLEMENT}",
        )
    ).one()
    rows = {row["k"]: row["v"] for row in json.loads(decision.content_json)["rows"]}
    assert REJECT in rows["Choice"] and WORDS in rows["Choice"]


@pytest.mark.parametrize(
    ("needs", "named"),
    [((APPROVE,), "default cannot need words"), (("Something else",), "not options")],
    ids=["the-default", "not-an-option"],
)
def test_needs_words_must_name_a_non_default_option(db_session, ticket, needs, named):
    with pytest.raises(ValueError, match=named):
        _ask(db_session, ticket, needs_words=needs)


@pytest.mark.parametrize(
    ("choice", "words", "expected"),
    [
        (REJECT, "", REJECT),
        ("", WORDS, WORDS),
        (REJECT, REJECT, REJECT),
        (REJECT, WORDS, f"{REJECT}\nIn the operator's words: {WORDS}"),
    ],
    ids=["pick-only", "words-only", "same-text", "both"],
)
def test_a_pick_and_typed_words_combine(choice, words, expected):
    assert with_operator_words(choice, words) == expected
