"""A control-plane intervention a person resolves ends in its root-cause guard.

lg-tickets-reach-2986. AC1: a harness/landing/routing intervention a person
resolves is linked to the open guard for its cause, or a bug is filed with the
evidence. AC2: the same cause attaches to the same guard, and the count shows on
it. AC3: a decision or a question files nothing.
"""

from __future__ import annotations

import json
import logging
from unittest import mock
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    DomainEvent,
    EventType,
    GuardLinkOutcome,
    InterventionCause,
    InterventionGuardLink,
    InterventionSource,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services import intervention_guard
from loregarden.services.autopilot_sign_off import RESOLVED_BY_AUTOMATION
from loregarden.services.intervention_guard import (
    GUARD_CREATED_BY,
    guard_cleared_block,
    guard_resolved_approval,
    snapshot_block,
    text_shape,
)
from loregarden.services.merge_queue_cards import QUEUE_CARD_PREFIX
from loregarden.services.operations.call import run_operation
from loregarden.services.operations.spec import Caller, OperationId, Transport
from loregarden.services.operator_relay_record import RESOLVED_BY_RELAY
from loregarden.services.tickets.ticket_state_payload import ticket_brief
from loregarden.services.tickets.ticket_state_service import state_change_payload
from sqlmodel import Session, func, select
from tests.factories import make_task_in_tree, make_workspace_ticket

HARNESS_REASON = "Lease expired for run 9f8e7d6c5b4a after 31 minutes"


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


def _ticket(session: Session) -> Ticket:
    return make_workspace_ticket(session, f"lg-guarded-{uuid4().hex[:8]}")


def _card(
    session: Session,
    ticket: Ticket,
    kind: ApprovalKind,
    *,
    title: str = "card",
    resolved_by: str = "",
    tool_name: str = "",
    stage_key: str = "implement",
) -> Approval:
    """A card a person (by default) has just resolved."""
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=kind,
        title=title,
        stage_key=stage_key,
        tool_name=tool_name,
        status=ApprovalStatus.APPROVED,
        resolved_at=utcnow(),
        resolved_by=resolved_by,
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)
    return approval


def _queue_card(session: Session, ticket: Ticket, **fields) -> Approval:
    return _card(
        session,
        ticket,
        ApprovalKind.HUMAN_ACTION,
        title=f"{QUEUE_CARD_PREFIX}PR #{uuid4().int % 9000 + 100} stopped: checks failed on main",
        **fields,
    )


def _block(session: Session, ticket: Ticket, kind: BlockKind, reason: str) -> None:
    """Put ``ticket`` in a block, logged as the metric reads it."""
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = kind
    ticket.blocking_issues = reason
    session.add(ticket)
    session.add(
        DomainEvent(
            type=EventType.TICKET_STATE_CHANGED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload_json=json.dumps(state_change_payload(ticket, actor="workflow")),
        )
    )
    session.commit()
    session.refresh(ticket)


def _guards(session: Session) -> list[Ticket]:
    return list(
        session.exec(
            select(Ticket).where(
                Ticket.work_item_type == WorkItemType.BUG,
                Ticket.last_updated_by == GUARD_CREATED_BY,
            )
        ).all()
    )


def _link_count(session: Session) -> int:
    return session.exec(select(func.count()).select_from(InterventionGuardLink)).one()


# AC1 — no guard yet: a bug is filed with the evidence.


def test_a_landing_card_a_person_resolved_files_a_bug_with_the_evidence(db_session):
    ticket = _ticket(db_session)
    card = _queue_card(db_session, ticket)

    result = guard_resolved_approval(db_session, card)

    assert result.outcome is GuardLinkOutcome.FILED
    assert result.cause is InterventionCause.LANDING
    assert result.attach_count == 1
    bug = db_session.get(Ticket, result.guard_ticket_id)
    assert bug is not None and bug.work_item_type is WorkItemType.BUG
    assert bug.last_updated_by == GUARD_CREATED_BY
    assert bug.state not in (TicketState.DONE, TicketState.WONT_DO)
    # The evidence: the cause, the card it came from, and the ticket it was on.
    assert InterventionCause.LANDING.value in bug.description
    assert card.id in bug.description
    assert ticket.external_id in bug.description
    parent = db_session.get(Ticket, bug.parent_ticket_id)
    assert parent is not None and parent.work_item_type is WorkItemType.MILESTONE


def test_a_bug_the_tracker_refuses_is_reported_failed_not_raised(db_session, caplog):
    """The person's resolution already committed; the refusal must not reach them."""
    ticket = _ticket(db_session)
    card = _queue_card(db_session, ticket)
    caplog.set_level(logging.WARNING, logger=intervention_guard.logger.name)

    with mock.patch.object(
        intervention_guard.TicketService, "create_ticket", side_effect=ValueError("no workflow")
    ):
        result = guard_resolved_approval(db_session, card)

    assert (result.outcome, result.error) == (GuardLinkOutcome.FAILED, "no workflow")
    assert _link_count(db_session) == 0
    assert [r.getMessage().endswith(": no workflow") for r in caplog.records] == [True]


def test_a_guard_for_a_workspace_that_is_gone_is_reported_failed(db_session):
    resolved = intervention_guard._Resolved(
        workspace_id="ws-gone",
        ticket_id=None,
        cause=InterventionCause.LANDING,
        signature="sig",
        source=InterventionSource.APPROVAL,
        record_id="rec-1",
        detail="",
    )

    result = intervention_guard._file_guard(db_session, resolved)

    assert (result.outcome, result.error) == (
        GuardLinkOutcome.FAILED,
        "workspace ws-gone not found",
    )
    assert _guards(db_session) == []


def test_a_harness_block_a_person_cleared_files_a_bug(db_session):
    ticket = _ticket(db_session)
    _block(db_session, ticket, BlockKind.HARNESS, HARNESS_REASON)
    before = snapshot_block(ticket)
    assert before is not None

    result = guard_cleared_block(db_session, ticket, before)

    assert result.outcome is GuardLinkOutcome.FILED
    assert result.cause is InterventionCause.HARNESS
    bug = db_session.get(Ticket, result.guard_ticket_id)
    assert bug is not None and HARNESS_REASON in bug.description


# AC1 — an open guard exists: the intervention is linked to it. AC2 — no duplicate.


def test_the_same_cause_again_attaches_to_the_open_guard_and_counts(db_session):
    first = guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))
    second = guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))
    third = guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))

    assert first.outcome is GuardLinkOutcome.FILED
    assert second.outcome is GuardLinkOutcome.ATTACHED
    assert third.outcome is GuardLinkOutcome.ATTACHED
    assert first.guard_ticket_id == second.guard_ticket_id == third.guard_ticket_id
    assert third.attach_count == 3
    assert len(_guards(db_session)) == 1


def test_the_same_harness_cause_on_other_runs_attaches_to_one_guard(db_session):
    results = []
    for run, minutes in (("0a1b2c3d4e5f", 31), ("abcdef012345", 47)):
        ticket = _ticket(db_session)
        _block(
            db_session,
            ticket,
            BlockKind.HARNESS,
            f"Lease expired for run {run} after {minutes} minutes",
        )
        before = snapshot_block(ticket)
        assert before is not None
        results.append(guard_cleared_block(db_session, ticket, before))

    assert [r.outcome for r in results] == [GuardLinkOutcome.FILED, GuardLinkOutcome.ATTACHED]
    assert results[0].guard_ticket_id == results[1].guard_ticket_id


def test_a_different_cause_files_its_own_guard(db_session):
    landing = guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))
    routing = guard_resolved_approval(
        db_session,
        _card(
            db_session, _ticket(db_session), ApprovalKind.REWORK_PAUSE, title="Rework loop paused"
        ),
    )

    assert routing.outcome is GuardLinkOutcome.FILED
    assert routing.cause is InterventionCause.ROUTING
    assert routing.guard_ticket_id != landing.guard_ticket_id


def test_resolving_one_intervention_twice_links_it_once(db_session):
    card = _queue_card(db_session, _ticket(db_session))
    guard_resolved_approval(db_session, card)

    again = guard_resolved_approval(db_session, card)

    assert again.outcome is GuardLinkOutcome.ALREADY_LINKED
    assert again.attach_count == 1
    assert _link_count(db_session) == 1


def test_a_closed_guard_is_not_attached_to_the_next_occurrence_files_anew(db_session):
    first = guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))
    closed = db_session.get(Ticket, first.guard_ticket_id)
    assert closed is not None
    closed.state = TicketState.DONE
    db_session.add(closed)
    db_session.commit()

    again = guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))

    assert again.outcome is GuardLinkOutcome.FILED
    assert again.guard_ticket_id != first.guard_ticket_id
    assert again.attach_count == 1


def test_the_attach_count_is_on_the_guard_tickets_brief(db_session):
    first = guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))
    guard_resolved_approval(db_session, _queue_card(db_session, _ticket(db_session)))
    guard = db_session.get(Ticket, first.guard_ticket_id)
    assert guard is not None

    summary = ticket_brief(db_session, guard)["intervention_guard"]

    assert summary["attach_count"] == 2
    assert summary["cause"] == InterventionCause.LANDING.value
    assert len(summary["recent"]) == 2


def test_a_ticket_no_intervention_attaches_to_says_so_on_its_brief(db_session):
    assert ticket_brief(db_session, _ticket(db_session))["intervention_guard"] is None


# AC3 — decisions and questions file nothing.


@pytest.mark.parametrize(
    "kind",
    [ApprovalKind.BLOCK_DECISION, ApprovalKind.OPERATOR_QUESTION, ApprovalKind.CLI_QUESTION],
)
def test_a_decision_or_question_card_files_nothing(db_session, kind):
    result = guard_resolved_approval(db_session, _card(db_session, _ticket(db_session), kind))

    assert result.outcome is GuardLinkOutcome.NOT_GUARDED
    assert result.cause in (InterventionCause.DECISION, InterventionCause.QUESTION)
    assert _guards(db_session) == []
    assert _link_count(db_session) == 0


@pytest.mark.parametrize("kind", [BlockKind.DECISION, BlockKind.ANSWERS])
def test_a_decision_or_question_block_files_nothing(db_session, kind):
    ticket = _ticket(db_session)
    _block(db_session, ticket, kind, "Two valid approaches; pick one")
    before = snapshot_block(ticket)
    assert before is not None

    result = guard_cleared_block(db_session, ticket, before)

    assert result.outcome is GuardLinkOutcome.NOT_GUARDED
    assert _guards(db_session) == []
    assert _link_count(db_session) == 0


@pytest.mark.parametrize("resolved_by", [RESOLVED_BY_AUTOMATION])
def test_a_card_the_control_plane_settled_files_nothing(db_session, resolved_by):
    card = _queue_card(db_session, _ticket(db_session), resolved_by=resolved_by)

    assert guard_resolved_approval(db_session, card).outcome is GuardLinkOutcome.NOT_GUARDED
    assert _guards(db_session) == []


def test_the_operator_relay_counts_as_a_person(db_session):
    card = _queue_card(db_session, _ticket(db_session), resolved_by=RESOLVED_BY_RELAY)

    assert guard_resolved_approval(db_session, card).outcome is GuardLinkOutcome.FILED


# The entry points a person uses.


def _blocked_task(session: Session) -> Ticket:
    ticket = make_task_in_tree(session, f"guarded {uuid4().hex[:6]}")
    _block(session, ticket, BlockKind.HARNESS, HARNESS_REASON)
    return ticket


def _requeue(session: Session, ticket: Ticket, *, orchestrated: bool) -> None:
    run_operation(
        session,
        OperationId.TICKET_REQUEUE,
        {"ticket_id": ticket.id, "reason": "lease renewed by hand"},
        Caller(transport=Transport.MCP, orchestrated=orchestrated),
    )


def test_a_person_requeueing_a_harness_block_files_its_guard(db_session):
    ticket = _blocked_task(db_session)

    _requeue(db_session, ticket, orchestrated=False)

    links = db_session.exec(select(InterventionGuardLink)).all()
    assert [(link.ticket_id, link.cause) for link in links] == [
        (ticket.id, InterventionCause.HARNESS)
    ]


def test_a_supervised_run_requeueing_a_block_files_nothing(db_session):
    _requeue(db_session, _blocked_task(db_session), orchestrated=True)

    assert _link_count(db_session) == 0


def test_a_person_moving_a_ticket_out_of_its_block_files_its_guard(db_session):
    ticket = _blocked_task(db_session)

    run_operation(
        db_session,
        OperationId.TICKET_UPDATE,
        {"ticket_id": ticket.id, "state": TicketState.WONT_DO.value},
        Caller(transport=Transport.REST),
    )

    assert _link_count(db_session) == 1


def test_the_inbox_ignoring_a_landing_card_files_its_guard(client, db_session):
    ticket = _ticket(db_session)
    card = _queue_card(db_session, ticket)
    card.status = ApprovalStatus.PENDING
    card.resolved_at = None
    db_session.add(card)
    db_session.commit()

    response = client.post(
        f"/api/inbox/approvals/{card.id}", json={"action": "ignore", "response": "handled by hand"}
    )

    assert response.status_code == 200, response.text
    db_session.expire_all()
    links = db_session.exec(select(InterventionGuardLink)).all()
    assert [(link.record_id, link.cause, link.filed_guard) for link in links] == [
        (card.id, InterventionCause.LANDING, True)
    ]


def test_text_shape_masks_what_varies_between_occurrences():
    assert text_shape("Lease expired for run 9f8e7d6c5b4a after 31 minutes") == text_shape(
        "Lease expired for run 0a1b2c3d4e5f after 7 minutes"
    )
    assert text_shape("gate failed on lg-foo-12 at /tmp/x/y.py") == text_shape(
        "gate failed on blob-bar-3 at /var/z.py"
    )
    assert text_shape("Lease expired") != text_shape("Worktree missing")
