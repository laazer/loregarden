"""A required handoff item cannot be stored short of complete.

The verdict holds the stage that wrote a handoff on every required item that is
not complete, and a deferral names work for a later stage, so the author could
never clear it: lg-cycles-one-2891 and lg-work-model-2945 each looped on their
own stage until the loop detector paused them. `handoff_writer` is the only
writer of the kind (`test_artifact_kind_owners`), so refusing it there refuses
it everywhere.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    StageReportStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.handoff_deferral_invariant import (
    tickets_held_on_a_required_deferral,
    tickets_held_on_an_unfinished_required_item,
)
from loregarden.services.handoff_requirements import GATE_MODULE_RELPATH
from loregarden.services.handoff_store import latest_handoff_doc
from loregarden.services.handoff_writer import HandoffWriteError, write_handoff
from loregarden.services.stages.stage_verdict import _handoff_signals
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
    # `blocked` is not offered: the verdict holds the stage on it exactly as on
    # a deferral, so a person's hands go through loregarden_block_ticket.
    for alternative in ("'complete'", "'required': false", "loregarden_block_ticket"):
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


# --------------------------------------------------------------------------- #
# lg-intervention-guards-3260: every shortfall is refused at write time, all of
# them named, from the same definition the verdict holds the stage on.
# --------------------------------------------------------------------------- #


def _gate_with_catalog(session, ticket, keys: list[str]) -> None:
    """A workspace gate module whose pair catalog requires `keys` for scoper -> planner."""
    repo = Path(session.get(Workspace, ticket.workspace_id).repo_path)
    gate = repo / GATE_MODULE_RELPATH
    gate.parent.mkdir(parents=True, exist_ok=True)
    entries = [{"item_key": key, "required": True} for key in keys]
    gate.write_text(f"PAIR_CATALOGS = {{('ticket_scoper', 'planner'): {entries!r}}}\n")


def test_every_required_item_short_of_complete_is_refused_and_named(session, ticket):
    _gate_with_catalog(session, ticket, ["catalog_only_key"])
    checklist = [
        _item(item_key="done_item", status="complete"),
        _item(item_key="open_item", status="incomplete"),
        _item(item_key="stuck_item", status="blocked"),
        _item(item_key="later_item", status="deferred"),
        _item(item_key="optional_item", status="incomplete", required=False),
    ]

    with pytest.raises(HandoffWriteError) as refused:
        write_handoff(
            session,
            ticket_id=ticket.external_id,
            workspace_slug="wsx",
            from_agent="ticket_scoper",
            to_agent="planner",
            checklist=checklist,
        )

    message = str(refused.value)
    assert "4 required item(s)" in message
    assert "checklist[1] 'open_item' is required and 'incomplete'" in message
    assert "checklist[2] 'stuck_item' is required and 'blocked'" in message
    assert "checklist[3] 'later_item' is required and 'deferred'" in message
    assert "missing item 'catalog_only_key' is required for this pair" in message
    assert "done_item" not in message
    assert "optional_item" not in message
    assert latest_handoff_doc(session, ticket.id) is None


def test_the_backstop_still_holds_a_stage_whose_handoff_never_went_through_the_tool(
    session, ticket
):
    """An agent that never calls the tool: the stored document still holds its stage."""
    _stored_handoff(session, ticket, [_item(status="incomplete")])

    signals = _handoff_signals(session, ticket, stage_key="triage")

    assert [(s.item_key, s.outcome) for s in signals] == [
        ("handoff:regression_test_shape incomplete", StageReportStatus.NEEDS_REWORK)
    ]


@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize("status", ["complete", "incomplete", "deferred", "blocked"])
def test_the_writer_refuses_exactly_what_the_verdict_would_hold_on(
    session, ticket, status, required
):
    """One definition. The same checklist, written through the tool and stored past it
    (as a pre-guard handoff is): the writer refuses it iff the verdict holds the stage,
    and names every item the verdict names."""
    item = _item(status=status, required=required, evidence="did it")
    try:
        _write(session, ticket, item)
    except HandoffWriteError as exc:
        refused = str(exc)
    else:
        refused = ""

    _stored_handoff(session, ticket, [item])
    held = [s.item_key for s in _handoff_signals(session, ticket, stage_key="triage")]

    assert bool(refused) == bool(held)
    for name in held:
        key = name.removeprefix("handoff:").rsplit(" ", 1)[0]
        assert repr(key) in refused


def test_the_detector_reports_an_open_ticket_whose_latest_handoff_leaves_a_required_item_open(
    session, ticket
):
    _stored_handoff(session, ticket, [_item(status="incomplete", required=False)])
    assert tickets_held_on_an_unfinished_required_item(session) == []

    artifact = _stored_handoff(
        session, ticket, [_item(status="incomplete"), _item(item_key="b", status="blocked")]
    )
    found = tickets_held_on_an_unfinished_required_item(session)

    assert [v.subject_id for v in found] == [artifact.id]
    assert "regression_test_shape, b" in found[0].detail

    # A deferral is the other invariant's, so it is not reported twice.
    _stored_handoff(session, ticket, [_item()])
    assert tickets_held_on_an_unfinished_required_item(session) == []
