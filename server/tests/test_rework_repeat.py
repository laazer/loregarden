"""The second rejection over the same code says so (lmkr-deploy-product-36)."""

from __future__ import annotations

import pytest
from loregarden.agents.stage_context import build_orchestration_context
from loregarden.models.domain import AgentRun, RunStatus, Ticket
from loregarden.services.rework_feedback import record_rework_feedback
from loregarden.services.rework_repeat import repeat_notice, repeated_modules
from loregarden.services.seed import seed_database
from sqlmodel import Session
from tests.factories import make_workspace_ticket

FIRST = "app/runtime_env.py:434 reads credentials with no environment check"
SECOND = "`runtime_env._merge()` only checks for a run id, so a plain workflow still gets them"


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    seed_database(db_session)
    return make_workspace_ticket(db_session, "rework-repeat")


def _sent_back(session: Session, ticket: Ticket, *contexts: str) -> None:
    for context in contexts:
        record_rework_feedback(
            session, ticket, target_stage="implement", from_stage="verify", context=context
        )


@pytest.mark.parametrize(
    ("rounds", "expected"),
    [
        ([FIRST, SECOND], {"runtime_env": [1, 2]}),
        ([FIRST, "app/other.py is slow", SECOND], {"runtime_env": [1, 3]}),
        ([FIRST], {}),
        ([FIRST, SECOND, "app/other.py is slow"], {}),
        (["tests/test_a.py fails", "tests/test_a.py still fails"], {}),
        (["a/__init__.py exports x", "b/__init__.py exports y"], {}),
        (["runtime_envelope.py drops x", FIRST], {}),
    ],
    ids=["named", "skipping-a-round", "first", "moved-on", "tests", "common-name", "prefix"],
)
def test_which_rounds_are_about_the_same_code(rounds, expected):
    assert repeated_modules(rounds) == expected


def test_the_appended_criteria_are_not_what_a_round_is_about():
    criteria = "\n\nAcceptance criteria reported unmet:\n- app/settings.py holds the key"
    assert repeated_modules(["app/a.py leaks" + criteria, "app/b.py leaks" + criteria]) == {}


def test_the_next_implementer_is_told_to_cover_every_path(db_session, ticket):
    _sent_back(db_session, ticket, FIRST, SECOND)
    run = AgentRun(
        run_code="again",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()

    prompt = build_orchestration_context(ticket=ticket, run=run, stage_def=None, session=db_session)

    assert "`runtime_env` in rounds 1, 2" in prompt
    assert prompt.index("list every path") < prompt.index(FIRST)


def test_a_handoff_between_implementers_is_not_a_rejection(db_session, ticket):
    record_rework_feedback(
        db_session,
        ticket,
        target_stage="implement",
        from_stage="implement",
        context="runtime_env.py is yours",
        handoff_to="backend_implementer",
    )
    _sent_back(db_session, ticket, SECOND)
    assert repeat_notice(db_session, ticket, "implement") == ""
