"""A plan is refused until its ticket's claims were checked and its scope settled."""

from __future__ import annotations

import pytest
from loregarden.models.domain import Ticket
from loregarden.models.domain.survey_enums import SurveyTicketAction
from loregarden.models.domain.survey_tables import SurveyPassTicket
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.plan_premises import PlanPremiseError
from sqlmodel import Session
from tests.survey_support import build_world, running_pass, write_tree

HOLDS = {"claim": "POST has no Origin check", "checked": "main.py:46", "holds": True}
FALSE = {"claim": "the API binds 127.0.0.1", "checked": "start.sh:34", "holds": False}
CORRECTION = "start.sh binds 0.0.0.0."


@pytest.fixture(name="ctx")
def ctx_fixture(isolated_db, tmp_path):
    with Session(isolated_db) as session:
        world = build_world(session)
        _, survey_pass = running_pass(session, world, write_tree(tmp_path / "c", {"a.py": "x"}))
        ticket = session.get(Ticket, world.feature_id)
        ticket.description = "The API binds 127.0.0.1."
        ticket.acceptance_criteria_json = serialize_criteria(["a", "b", "c"])
        session.add(ticket)
        session.commit()
        yield session, ticket, survey_pass


def _attach(session, ticket, **content):
    body = {"approach": "x", "modules_touched": ["main.py"], "premises_checked": [HOLDS]} | content
    return OrchestrationCallbackService(session).attach_artifact(
        ticket, kind="plan", title="Plan", content=body
    )


@pytest.mark.parametrize(
    "premises",
    [None, [], "checked", [{"claim": "x"}], [HOLDS | {"checked": " "}], [HOLDS | {"claim": ""}]],
    ids=["missing", "empty", "prose", "no-verdict", "nowhere", "no-claim"],
)
def test_a_plan_that_checked_nothing_is_refused(ctx, premises):
    session, ticket, _ = ctx
    with pytest.raises(PlanPremiseError, match="premises_checked"):
        _attach(session, ticket, premises_checked=premises)


def test_a_false_claim_is_refused_until_the_ticket_says_otherwise(ctx):
    session, ticket, _ = ctx
    for premise in (FALSE, FALSE | {"correction": CORRECTION}):
        with pytest.raises(PlanPremiseError, match="does not hold, and the ticket does not say so"):
            _attach(session, ticket, premises_checked=[HOLDS, premise])

    ticket.description = "The API has no Origin check, and start.sh\n  binds 0.0.0.0."
    assert _attach(session, ticket, premises_checked=[FALSE | {"correction": CORRECTION}]).id


def test_a_ticket_surveys_outgrew_is_planned_once_its_scope_is_settled(ctx):
    session, ticket, survey_pass = ctx
    assert _attach(session, ticket).id
    session.add(
        SurveyPassTicket(
            pass_id=survey_pass.id,
            ticket_id=ticket.id,
            action=SurveyTicketAction.APPENDED,
            criteria_added=2,
        )
    )
    session.commit()
    for settled in ({}, {"survey_scope": " "}):
        with pytest.raises(PlanPremiseError, match="surveys have added 2 .* the 1 of its own"):
            _attach(session, ticket, **settled)
    assert _attach(session, ticket, survey_scope="kept a; b and c went to lg-x-9").id
