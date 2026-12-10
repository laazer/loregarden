"""A stage card answers for its stage only while that stage is still in the
status the card stands on: a park on AWAITING, a rework pause on BLOCKED, a
block's handover until its stage has run.

2ce552c3 on lmkr-execution-leaves-11 parked `plan` for a missing report
contract. The ticket was requeued once that was fixed, the planner ran and
passed, and the card stayed pending: its Reject ("Leave parked") and Ignore
would have set the stage BLOCKED, and its Approve re-pended it.
"""

from unittest import mock

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    OrchestrationDriver,
    RunStatus,
    StageStatus,
)
from loregarden.models.domain.workflow_monitor import AUTOFIX_REFUSED_TITLE
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.requeue import requeue_stage
from loregarden.services.stale_stage_card_invariant import (
    close_stale_stage_card_violations,
    stale_stage_cards,
)
from loregarden.services.stale_stage_cards import (
    OUTLIVES_ITS_STAGE,
    STANDS_ON,
    SUPERSEDED_BY,
    stage_status,
)
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session
from tests.test_stage_parking import parked_fixture  # noqa: F401  (the `parked` fixture)


def _move_stage(session: Session, ticket, stage_key: str, status: StageStatus) -> None:
    """Take the parked stage out of AWAITING the way a requeue does: no dispatch."""
    orch = OrchestrationService(session)
    instance, stages = orch._resolve_stages(ticket)
    set_stage_status(ticket, instance, stages, stage_key, status)
    session.add(ticket)
    session.add(instance)
    session.commit()


def _settle(session: Session, run) -> None:
    OrchestrationService(session).complete_run(run, status=RunStatus.CANCELLED)


@pytest.fixture(name="requeued")
def requeued_fixture(db_session: Session, parked):
    """The parked ticket after a requeue: the stage is PENDING, the card still pending."""
    ticket, run, approval, stage_key = parked
    _settle(db_session, run)
    _move_stage(db_session, ticket, stage_key, StageStatus.PENDING)
    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.PENDING
    return ticket, approval, stage_key


@pytest.mark.parametrize("approved", [True, False])
def test_answering_a_stale_park_is_refused_and_changes_nothing(db_session, requeued, approved):
    ticket, approval, stage_key = requeued

    with (
        mock.patch("loregarden.services.orchestration_resume.schedule_orchestration"),
        pytest.raises(ValueError, match=f"'{stage_key}', which is pending now.*Ignore it"),
    ):
        ApprovalService(db_session).resolve(approval.id, approved=approved)

    db_session.refresh(approval)
    db_session.refresh(ticket)
    assert approval.status is ApprovalStatus.PENDING
    assert stage_status(db_session, ticket, stage_key) is StageStatus.PENDING
    assert not ticket.dispatch_waiver_stage_key


def test_ignoring_a_stale_park_closes_it_without_blocking_the_stage(db_session, requeued):
    ticket, approval, stage_key = requeued

    ApprovalService(db_session).ignore(approval.id, reason="stale: requeued since")

    db_session.refresh(approval)
    db_session.refresh(ticket)
    assert approval.status is ApprovalStatus.IGNORED
    assert stage_status(db_session, ticket, stage_key) is StageStatus.PENDING
    assert not ticket.blocking_issues


def test_ignoring_a_live_park_still_declines_the_stage(db_session, parked):
    """The fix must not turn every Ignore into a no-op: a park that is still
    parked is declined, as before."""
    ticket, _, approval, stage_key = parked

    ApprovalService(db_session).ignore(approval.id, reason="not now")

    db_session.refresh(ticket)
    assert stage_status(db_session, ticket, stage_key) is StageStatus.BLOCKED


def test_dispatching_the_stage_closes_its_park(db_session, parked):
    ticket, run, approval, stage_key = parked
    _settle(db_session, run)

    OrchestrationService(db_session).start_run(ticket, stage_key=stage_key)

    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.IGNORED
    assert approval.resolved_by == SUPERSEDED_BY


def test_starting_the_stage_over_mcp_closes_its_park(db_session, parked):
    ticket, run, approval, stage_key = parked
    _settle(db_session, run)
    callbacks = OrchestrationCallbackService(db_session)
    orch_run = callbacks.start_orchestration_run(
        ticket, driver=OrchestrationDriver.EXTERNAL_MCP, profile_slug="default"
    )

    callbacks.start_stage(orch_run, ticket, stage_key=stage_key)

    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.IGNORED
    assert approval.resolved_by == SUPERSEDED_BY


def test_the_invariant_closes_a_stale_park_and_leaves_a_live_one(db_session, parked):
    ticket, run, approval, stage_key = parked
    assert stale_stage_cards(db_session) == []

    _settle(db_session, run)
    _move_stage(db_session, ticket, stage_key, StageStatus.PENDING)
    found = stale_stage_cards(db_session)

    assert [v.subject_id for v in found] == [approval.id]
    assert close_stale_stage_card_violations(db_session, found) == 1
    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.IGNORED
    assert stale_stage_cards(db_session) == []


def test_every_approval_kind_says_whether_it_stands_on_its_stage():
    """A new kind that carries a stage key must decide what makes it stale.
    Leaving it out is how pauses and handovers leaked for weeks after parks
    were fixed: each kind was found stale one inbox cleanup at a time."""
    assert set(STANDS_ON) | set(OUTLIVES_ITS_STAGE) == set(ApprovalKind)
    assert not set(STANDS_ON) & set(OUTLIVES_ITS_STAGE)


def _card(
    session: Session, ticket, stage_key: str, kind: ApprovalKind, title: str = ""
) -> Approval:
    card = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=kind,
        title=title or f"{kind.value} on {stage_key}",
        stage_key=stage_key,
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    return card


@pytest.fixture(name="settled")
def settled_fixture(db_session: Session, parked):
    """The parked ticket with its park answered away and its run settled, so
    only the cards a test adds are pending on the stage."""
    ticket, run, park, stage_key = parked
    _settle(db_session, run)
    _move_stage(db_session, ticket, stage_key, StageStatus.BLOCKED)
    db_session.refresh(park)
    if park.status is ApprovalStatus.PENDING:
        db_session.delete(park)
        db_session.commit()
    return ticket, stage_key


@pytest.mark.parametrize(
    ("kind", "live", "stale"),
    [
        (ApprovalKind.REWORK_PAUSE, StageStatus.BLOCKED, StageStatus.PENDING),
        (ApprovalKind.HUMAN_ACTION, StageStatus.PENDING, StageStatus.DONE),
        (ApprovalKind.HUMAN_ACTION, StageStatus.BLOCKED, StageStatus.WONT_DO),
    ],
)
def test_the_invariant_closes_a_card_once_its_stage_moves_on(
    db_session, settled, kind, live, stale
):
    ticket, stage_key = settled
    _move_stage(db_session, ticket, stage_key, live)
    card = _card(db_session, ticket, stage_key, kind)
    assert stale_stage_cards(db_session) == []

    _move_stage(db_session, ticket, stage_key, stale)
    found = stale_stage_cards(db_session)

    assert [v.subject_id for v in found] == [card.id]
    assert close_stale_stage_card_violations(db_session, found) == 1
    db_session.refresh(card)
    assert card.status is ApprovalStatus.IGNORED
    assert card.resolved_by == SUPERSEDED_BY


@pytest.mark.parametrize(
    ("kind", "title"),
    [
        (ApprovalKind.BLOCK_DECISION, ""),
        (ApprovalKind.OPERATOR_QUESTION, ""),
        (ApprovalKind.HUMAN_ACTION, AUTOFIX_REFUSED_TITLE),
    ],
)
def test_a_card_that_outlives_its_stage_is_left_pending(db_session, settled, kind, title):
    """lg-code-knowledge-1342's ui-design decision holds its gate with ui-design
    done; the monitor's refusal stands on its finding, not its stage."""
    ticket, stage_key = settled
    card = _card(db_session, ticket, stage_key, kind, title)

    _move_stage(db_session, ticket, stage_key, StageStatus.DONE)

    assert stale_stage_cards(db_session) == []
    db_session.refresh(card)
    assert card.status is ApprovalStatus.PENDING


def test_requeueing_the_stage_closes_its_rework_pause(db_session, settled):
    """lg-code-knowledge-1354: requeued at verify, its implement ran, and the
    verify pause stayed in the inbox for hours."""
    ticket, stage_key = settled
    pause = _card(db_session, ticket, stage_key, ApprovalKind.REWORK_PAUSE)
    handover = _card(db_session, ticket, stage_key, ApprovalKind.HUMAN_ACTION)

    requeue_stage(
        db_session,
        OrchestrationService(db_session),
        ticket,
        stage_key=stage_key,
        reason="the operator fixed it",
        actor="operator",
    )

    db_session.refresh(pause)
    db_session.refresh(handover)
    assert pause.status is ApprovalStatus.IGNORED
    assert pause.resolved_by == SUPERSEDED_BY
    # The handover asks for work before the stage runs; a requeue has not run it.
    assert handover.status is ApprovalStatus.PENDING


def test_answering_a_stale_rework_pause_is_refused(db_session, settled):
    """Approve accepts the stage as passed: on a stage already re-pended it
    would mark DONE a stage nobody ran."""
    ticket, stage_key = settled
    pause = _card(db_session, ticket, stage_key, ApprovalKind.REWORK_PAUSE)
    _move_stage(db_session, ticket, stage_key, StageStatus.PENDING)

    with pytest.raises(ValueError, match="which is pending now"):
        ApprovalService(db_session).resolve(pause.id, approved=True)

    db_session.refresh(pause)
    assert pause.status is ApprovalStatus.PENDING
