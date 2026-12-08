"""A required handoff item cannot be deferred.

The verdict holds the stage that wrote a handoff on every required item that is
not complete, and a deferral names work for a later stage, so the author could
never clear it: lg-cycles-one-2891 and lg-work-model-2945 each looped on their
own stage until the loop detector paused them. `handoff_writer` is the only
writer of the kind (`test_artifact_kind_owners`), so refusing it there refuses
it everywhere.
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import Artifact, ArtifactKind, Ticket, TicketState, Workspace
from loregarden.services.handoff_deferral_invariant import tickets_held_on_a_required_deferral
from loregarden.services.handoff_store import latest_handoff_doc
from loregarden.services.handoff_writer import HandoffWriteError, write_handoff
from sqlmodel import Session
from tests.worktree_helpers import make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="ticket")
def ticket_fixture(session, tmp_path):
    repo = make_repo(tmp_path, name="repo")
    (repo / "project_board" / "checkpoints").mkdir(parents=True)
    workspace = Workspace(slug="wsx", name="WSX", repo_path=str(repo))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    ticket = Ticket(external_id="t1-demo", workspace_id=workspace.id, title="demo")
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _item(**overrides) -> dict:
    item = {
        "item_key": "regression_test_shape",
        "item": "Regression test shape",
        "required": True,
        "status": "deferred",
        "evidence": "belongs to test-design",
    }
    item.update(overrides)
    return item


def _write(session, ticket, item: dict) -> dict:
    return write_handoff(
        session,
        ticket_id=ticket.external_id,
        workspace_slug="wsx",
        from_agent="ticket_scoper",
        to_agent="planner",
        checklist=[item],
    )


def test_a_required_deferred_item_is_refused_naming_the_alternatives(session, ticket):
    with pytest.raises(HandoffWriteError) as refused:
        _write(session, ticket, _item())

    message = str(refused.value)
    assert "regression_test_shape" in message
    for alternative in ("'complete'", "'required': false", "'blocked'"):
        assert alternative in message
    assert latest_handoff_doc(session, ticket.id) is None


@pytest.mark.parametrize("required", ["true", "yes", 1])
def test_every_spelling_of_required_is_refused(session, ticket, required):
    """`required` is coerced from strings and ints; the guard reads the coerced value."""
    with pytest.raises(HandoffWriteError, match="required and 'deferred'"):
        _write(session, ticket, _item(required=required))


def test_a_deferral_on_an_item_that_is_not_required_is_still_stored(session, ticket):
    result = _write(session, ticket, _item(required=False))

    assert result["artifact_id"]
    stored = latest_handoff_doc(session, ticket.id)
    assert stored is not None
    assert stored["handoff"]["checklist"][0]["status"] == "deferred"


def _stored_handoff(session, ticket, checklist: list[dict]) -> Artifact:
    """A handoff written before the guard: stored directly, as history holds it."""
    artifact = Artifact(
        ticket_id=ticket.id,
        kind=ArtifactKind.HANDOFF,
        title="handoff",
        content_json=json.dumps(
            {
                "handoff": {
                    "from_agent": "ticket_scoper",
                    "to_agent": "planner",
                    "checklist": checklist,
                }
            }
        ),
    )
    session.add(artifact)
    session.commit()
    session.refresh(artifact)
    return artifact


def test_the_detector_reports_an_open_ticket_whose_latest_handoff_defers_a_required_item(
    session, ticket
):
    artifact = _stored_handoff(session, ticket, [_item()])

    found = tickets_held_on_a_required_deferral(session)

    assert [(v.subject_id, v.ticket_id) for v in found] == [(artifact.id, ticket.id)]
    assert "regression_test_shape" in found[0].detail


def test_the_detector_reads_only_the_latest_handoff_and_only_open_tickets(session, ticket):
    _stored_handoff(session, ticket, [_item()])
    _stored_handoff(session, ticket, [_item(status="complete")])
    assert tickets_held_on_a_required_deferral(session) == []

    _stored_handoff(session, ticket, [_item()])
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    assert tickets_held_on_a_required_deferral(session) == []


def test_the_detector_ignores_a_deferral_on_an_item_that_is_not_required(session, ticket):
    _stored_handoff(session, ticket, [_item(required=False)])
    assert tickets_held_on_a_required_deferral(session) == []
