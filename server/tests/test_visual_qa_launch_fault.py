"""A visual lane whose declared instance the machine refused to launch is held, not reworked.

lg-tickets-reach-2993. The workspace declares both files, so a `not_captured` is
the lane's word alone unless the server saw the launch fail. The launch tool now
records every launch a ticket's run makes (`services.instance_launch_record`);
a refusal the ticket's code cannot have caused, recorded this round by the
visual lane, is an environment fault. Anything else stays the lane's rework.

Launches go through the real `launch_for_run` and the real lore-eden
`launch_instance`, with only the manager's `launch` substituted, so the
`error_kind` the record reads is the one the tool actually answers with.
"""

from __future__ import annotations

import json
from unittest import mock
from uuid import uuid4

import pytest
from lore_eden.instances.manager import InstanceLaunchError
from lore_eden.instances.ports import NoFreePortError
from lore_eden.instances.templates import UnknownTemplateError
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp import local_instance_tools
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    BlockKind,
    StageReportStatus,
    Ticket,
    TicketState,
)
from loregarden.services.rework_feedback import rework_reroute_count
from loregarden.services.visual_qa_result import visual_qa_environment_fault
from sqlmodel import Session, select
from tests.factories import make_agent_run
from tests.test_visual_qa_lane_holds import (
    OTHER_LANES,
    REVIEW,
    _declare_capture_runner,
    _declare_runner,
    _human_action_cards,
    _lane_verdict,
    _members,
    _reconcile_review,
    _record_not_captured,
    ticket_fixture,  # noqa: F401 - the fixture these cases run on
)

TEMPLATE = "tinkercg/web"
DID_NOT_START = ["the declared instance did not start"]


def _launch(session: Session, ticket: Ticket, *, agent_id: str, raises: Exception | None) -> dict:
    """One launch by a run of ``agent_id`` on ``ticket``, through the real tool body."""
    run = make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"launch-{uuid4().hex[:8]}",
        agent_id=agent_id,
        stage_key=REVIEW,
    )
    if raises is None:
        reply = json.dumps({"ok": True, "instance": {"id": "i-1", "state": "ready"}})
        with mock.patch.object(local_instance_tools, "launch_instance", return_value=reply):
            out = local_instance_tools.launch_for_run(
                session, None, {"template": TEMPLATE}, orchestrated=True, run_id=run.id
            )
    else:
        manager = mock.Mock()
        manager.launch.side_effect = raises
        with mock.patch.object(local_instance_tools, "get_instance_manager", return_value=manager):
            out = local_instance_tools.launch_for_run(
                session, None, {"template": TEMPLATE}, orchestrated=True, run_id=run.id
            )
    return json.loads(out)


def _refused(session: Session, ticket: Ticket, agent_id: str = VISUAL_QA_AGENT_ID) -> dict:
    return _launch(
        session, ticket, agent_id=agent_id, raises=NoFreePortError("no free port in 8300-8999")
    )


# ---- AC1: a recorded environment refusal holds the stage without a round ---------------


@pytest.mark.parametrize(
    "raises",
    [
        NoFreePortError("no free port on 127.0.0.1 in 8300-8999"),
        InstanceLaunchError("could not start 'npm' in /w: [Errno 2] No such file"),
    ],
    ids=["no_free_port", "launch_failed"],
)
def test_a_refused_launch_holds_the_visual_lane_as_an_environment_fault(
    db_session: Session, ticket: Ticket, raises: Exception
):
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    reply = _launch(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID, raises=raises)
    assert reply["ok"] is False, reply
    _record_not_captured(db_session, ticket, DID_NOT_START)

    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)

    assert verdict.status is StageReportStatus.BLOCKED
    assert verdict.block_kind is BlockKind.HUMAN_ACTION
    detail = " ".join(item.detail for item in verdict.unresolved)
    assert TEMPLATE in detail and reply["error_kind"] in detail, detail


def test_the_review_stage_is_held_and_no_round_is_charged(db_session: Session, ticket: Ticket):
    """AC1 end to end, through reconcile: blocked for a person, counter untouched.

    Moved here from `test_open_defect_repros.py`, where it was the strict-xfail repro.
    """
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _refused(db_session, ticket)
    _record_not_captured(db_session, ticket, DID_NOT_START)

    ok, _ = _reconcile_review(db_session, ticket, _members(db_session, ticket))

    db_session.refresh(ticket)
    assert ok is False
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    cards = _human_action_cards(db_session, ticket)
    assert len(cards) == 1 and TEMPLATE in cards[0].impact, cards


def test_the_fault_stays_scoped_to_the_visual_lane(db_session: Session, ticket: Ticket):
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _refused(db_session, ticket)
    _record_not_captured(db_session, ticket, DID_NOT_START)

    for agent_id in OTHER_LANES:
        assert visual_qa_environment_fault(db_session, ticket, agent_id=agent_id) == ""


# ---- AC2: without such a record, the non-capture is still sent back ---------------------


def _still_reworked(session: Session, ticket: Ticket) -> None:
    _record_not_captured(session, ticket, DID_NOT_START)
    verdict = _lane_verdict(session, ticket, VISUAL_QA_AGENT_ID)
    assert verdict.status is StageReportStatus.NEEDS_REWORK
    assert visual_qa_environment_fault(session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_no_launch_record_is_still_rework(db_session: Session, ticket: Ticket):
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _still_reworked(db_session, ticket)


def test_a_launch_that_came_up_is_still_rework(db_session: Session, ticket: Ticket):
    """The instance started (and may have crashed on the ticket's own code)."""
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    assert _launch(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID, raises=None)["ok"]
    _still_reworked(db_session, ticket)


def test_a_refusal_followed_by_a_launch_that_came_up_is_still_rework(
    db_session: Session, ticket: Ticket
):
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _refused(db_session, ticket)
    _launch(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID, raises=None)
    _still_reworked(db_session, ticket)


def test_a_refusal_the_lane_caused_is_still_rework(db_session: Session, ticket: Ticket):
    """A template the lane misnamed is its own mistake, not the machine's."""
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    reply = _launch(
        db_session, ticket, agent_id=VISUAL_QA_AGENT_ID, raises=UnknownTemplateError("tinker/x")
    )
    assert reply["ok"] is False
    _still_reworked(db_session, ticket)


def test_another_stages_refused_launch_does_not_excuse_the_lane(
    db_session: Session, ticket: Ticket
):
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _refused(db_session, ticket, agent_id="verifier")
    _still_reworked(db_session, ticket)


def test_an_earlier_rounds_refusal_does_not_excuse_this_round(db_session: Session, ticket: Ticket):
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _refused(db_session, ticket)
    _record_not_captured(db_session, ticket, DID_NOT_START)
    # The next round: the lane records not_captured again without launching.
    _still_reworked(db_session, ticket)


# ---- the record itself -------------------------------------------------------------------


def test_every_launch_by_a_tickets_run_is_recorded_and_a_runless_one_is_not(
    db_session: Session, ticket: Ticket
):
    _refused(db_session, ticket)
    manager = mock.Mock()
    manager.launch.side_effect = NoFreePortError("none")
    with mock.patch.object(local_instance_tools, "get_instance_manager", return_value=manager):
        local_instance_tools.launch_for_run(
            db_session, None, {"template": TEMPLATE}, orchestrated=False, run_id=""
        )

    kinds = db_session.exec(
        select(Artifact.kind).where(Artifact.kind == ArtifactKind.INSTANCE_LAUNCH)
    ).all()
    assert len(kinds) == 1


def test_an_unreadable_launch_record_is_rework_not_a_pass(db_session: Session, ticket: Ticket):
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _refused(db_session, ticket)
    record = db_session.exec(
        select(Artifact).where(Artifact.kind == ArtifactKind.INSTANCE_LAUNCH)
    ).one()
    record.content_json = "{}"
    db_session.add(record)
    db_session.commit()
    _still_reworked(db_session, ticket)
