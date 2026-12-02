"""Which open tickets look like a finding a survey is about to file as new."""

from loregarden.models.domain import TicketState
from loregarden.services.reference_survey.ticket_writer import similar_open_tickets
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session


def test_a_title_with_no_comparable_terms_matches_nothing(db_session: Session):
    workspace = make_workspace(db_session)
    make_ticket(db_session, workspace_id=workspace.id, title="Add a cap")
    assert similar_open_tickets(db_session, workspace.id, "Add a cap") == []


def test_the_closest_open_ticket_comes_first_and_closed_ones_never(db_session: Session):
    workspace = make_workspace(db_session)
    partial = make_ticket(db_session, workspace_id=workspace.id, title="Retry flaky push hooks")
    whole = make_ticket(
        db_session, workspace_id=workspace.id, title="Retry flaky push hooks before landing"
    )
    make_ticket(
        db_session,
        workspace_id=workspace.id,
        title="Retry flaky push hooks before landing",
        external_id="closed-twin",
        state=TicketState.DONE,
    )

    found = similar_open_tickets(db_session, workspace.id, "Retry flaky push hooks before landing")

    assert [t.id for t in found] == [whole.id, partial.id]
