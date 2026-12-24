"""The intervention metric counts what a person had to do, and only that."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    DomainEvent,
    EventType,
    OrchestratorDecision,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services.autopilot_sign_off import RESOLVED_BY_AUTOMATION
from loregarden.services.integration_conflict_card import CONFLICT_CARD_PREFIX
from loregarden.services.intervention_metric import (
    REPAIR_GRACE,
    InterventionCause,
    classify_approval,
    intervention_report,
    interventions_in_window,
)
from loregarden.services.merge_queue_cards import QUEUE_CARD_PREFIX
from loregarden.services.operator_relay_record import RESOLVED_BY_RELAY
from loregarden.services.orchestration_callbacks import HUMAN_ACTION_TITLE_PREFIX
from loregarden.services.publish_cards import PUBLISH_CARD_PREFIX
from loregarden.services.reference_survey.inbox import (
    CLONE_FAILED_TITLE_PREFIX,
    LICENCE_REFUSED_TITLE_PREFIX,
)
from loregarden.services.reference_survey.queue import ADMISSION_TITLE_PREFIX
from loregarden.services.tickets.ticket_state_service import state_change_payload
from loregarden.services.tree_ux_section import MISSING_UX_CARD_PREFIX
from sqlmodel import Session


class World:
    def __init__(self, session: Session, workspace: Workspace) -> None:
        self.session = session
        self.workspace = workspace
        self.now = utcnow()

    def ticket(self, *, state: TicketState = TicketState.IN_PROGRESS, **fields) -> Ticket:
        ticket = Ticket(
            external_id=f"im-{uuid4().hex[:8]}",
            workspace_id=self.workspace.id,
            title="Some work",
            state=state,
            work_item_type=WorkItemType.TASK,
            **fields,
        )
        self.session.add(ticket)
        self.session.commit()
        self.session.refresh(ticket)
        return ticket

    def approval(
        self,
        ticket: Ticket,
        kind: ApprovalKind,
        *,
        ago: timedelta = timedelta(hours=1),
        title: str = "card",
        resolved_by: str = "",
        resolved_after: timedelta | None = timedelta(minutes=5),
        tool_name: str = "",
        stage_key: str = "plan",
    ) -> Approval:
        created = self.now - ago
        approval = Approval(
            ticket_id=ticket.id,
            workspace_id=self.workspace.id,
            kind=kind,
            title=title,
            stage_key=stage_key,
            tool_name=tool_name,
            created_at=created,
            status=ApprovalStatus.PENDING if resolved_after is None else ApprovalStatus.APPROVED,
            resolved_at=None if resolved_after is None else created + resolved_after,
            resolved_by=resolved_by,
        )
        self.session.add(approval)
        self.session.commit()
        self.session.refresh(approval)
        return approval

    def event(self, ticket: Ticket, kind: EventType, payload: dict, at: datetime) -> None:
        self.session.add(
            DomainEvent(
                type=kind,
                workspace_id=self.workspace.id,
                ticket_id=ticket.id,
                payload_json=json.dumps(payload),
                created_at=at,
            )
        )
        self.session.commit()

    def block(
        self,
        ticket: Ticket,
        *,
        ago: timedelta,
        lasted: timedelta | None,
        actor: str = "workflow",
        block_kind: BlockKind | None = None,
    ) -> None:
        """A block entered ``ago`` and cleared after ``lasted`` (None: still blocked)."""
        payload = {"state": "blocked", "actor": actor}
        if block_kind is not None:
            payload["block_kind"] = block_kind.value
        start = self.now - ago
        self.event(ticket, EventType.TICKET_STATE_CHANGED, payload, start)
        if lasted is not None:
            self.event(
                ticket,
                EventType.TICKET_STATE_CHANGED,
                {"state": "in_progress", "actor": "workflow"},
                start + lasted,
            )

    def report(self, **kwargs):
        return intervention_report(self.session, workspace_slug=self.workspace.slug, **kwargs)


@pytest.fixture(name="world")
def world_fixture(db_session: Session, tmp_path) -> World:
    workspace = Workspace(slug=f"im-{uuid4().hex[:8]}", name="IM", repo_path=str(tmp_path))
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    return World(db_session, workspace)


def _causes(report) -> dict[InterventionCause, int]:
    return {row.cause: row.count for row in report.by_cause}


def _window_causes(world: World, **kwargs) -> dict[InterventionCause, int]:
    """The causes the WINDOW read, counted off its own rows.

    `report.by_cause` is the headline's breakdown and the headline is the
    attributable (approval-sourced) count, so a block-sourced row is not in it
    — by design (lg-carry-product-896): a tally that did not sum to the headline
    it sits under would be two answers to one number, one line apart.

    The cause MAPPING a block stands for (`block_kind_cause`) is unchanged, and
    the four tests below still assert exactly that mapping. What moved is the
    reader they assert it through: the window's rows rather than the report's
    breakdown. These rows are reported to the operator as `unattributable`,
    naming the record type and why it cannot tell a person from the harness, so
    none of them is dropped.
    """
    window = interventions_in_window(
        world.session, workspace_slug=world.workspace.slug, **{"days": 30, **kwargs}
    )
    return dict(Counter(i.cause for i in window.interventions))


def test_a_gate_a_person_signed_counts_and_one_the_control_plane_signed_does_not(world):
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE, stage_key="test-break")
    world.approval(
        ticket, ApprovalKind.WORKFLOW_GATE, stage_key="gate", resolved_by=RESOLVED_BY_AUTOMATION
    )

    report = world.report()

    assert _causes(report) == {InterventionCause.GATE: 1}
    assert report.automatic_excluded == 1


def test_an_answer_relayed_from_the_operator_is_still_a_person(world):
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.OPERATOR_QUESTION, resolved_by=RESOLVED_BY_RELAY)

    assert _causes(world.report()) == {InterventionCause.QUESTION: 1}


def test_pending_cards_count_because_a_person_was_asked(world):
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.BLOCK_DECISION, resolved_after=None)

    assert _causes(world.report()) == {InterventionCause.DECISION: 1}


def test_a_legacy_design_plan_sign_off_is_not_a_person(world):
    """Before the writer named itself, the run's sign-off left resolved_by empty."""
    ticket = world.ticket()
    signed = world.approval(
        ticket, ApprovalKind.WORKFLOW_GATE, stage_key="plan", resolved_after=timedelta(0)
    )
    world.event(
        ticket,
        EventType.ORCHESTRATOR_DECISION,
        {"decision": OrchestratorDecision.APPROVED_DESIGN_PLAN.value, "stage_key": "plan"},
        signed.resolved_at + timedelta(milliseconds=50),
    )
    # The same shape on another stage, with no sign-off in the history, is a person.
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE, stage_key="ui-design")

    report = world.report()

    assert _causes(report) == {InterventionCause.GATE: 1}
    assert report.automatic_excluded == 1


@pytest.mark.parametrize(
    ("kind", "title", "tool_name", "expected"),
    [
        (ApprovalKind.HUMAN_ACTION, f"{QUEUE_CARD_PREFIX}PR #1", "", InterventionCause.LANDING),
        (ApprovalKind.HUMAN_ACTION, f"{CONFLICT_CARD_PREFIX}x", "", InterventionCause.LANDING),
        (ApprovalKind.HUMAN_ACTION, f"{PUBLISH_CARD_PREFIX}x", "", InterventionCause.LANDING),
        (ApprovalKind.HUMAN_ACTION, f"{MISSING_UX_CARD_PREFIX}x", "", InterventionCause.GATE),
        (ApprovalKind.HUMAN_ACTION, f"{ADMISSION_TITLE_PREFIX}u", "", InterventionCause.PERMISSION),
        (ApprovalKind.HUMAN_ACTION, f"{CLONE_FAILED_TITLE_PREFIX}s", "", InterventionCause.HARNESS),
        (
            ApprovalKind.HUMAN_ACTION,
            f"{LICENCE_REFUSED_TITLE_PREFIX}s",
            "",
            InterventionCause.DECISION,
        ),
        (
            ApprovalKind.HUMAN_ACTION,
            f"{HUMAN_ACTION_TITLE_PREFIX}t",
            "",
            InterventionCause.HUMAN_WORK,
        ),
        (ApprovalKind.STAGE_PARK, "overlaps", "sibling_overlap", InterventionCause.OVERLAP),
        (ApprovalKind.STAGE_PARK, "parked", "", InterventionCause.ROUTING),
        (ApprovalKind.REWORK_PAUSE, "paused", "", InterventionCause.ROUTING),
        (ApprovalKind.CLI_PERMISSION, "Bash", "Bash", InterventionCause.PERMISSION),
        (ApprovalKind.CLI_QUESTION, "q", "AskUserQuestion", InterventionCause.QUESTION),
    ],
)
def test_each_card_writer_maps_to_its_cause(kind, title, tool_name, expected):
    approval = Approval(workspace_id="w", kind=kind, title=title, tool_name=tool_name)

    assert classify_approval(approval) is expected


def test_a_card_no_rule_knows_is_listed_not_dropped(world):
    ticket = world.ticket()
    card = world.approval(ticket, ApprovalKind.HUMAN_ACTION, title="Something new: x")

    report = world.report()

    assert report.interventions == 1
    assert _causes(report) == {InterventionCause.UNCLASSIFIED: 1}
    assert [row.record_id for row in report.unclassified] == [card.id]
    assert report.unclassified[0].ticket_external_id == ticket.external_id


def test_a_block_the_control_plane_repaired_quickly_is_not_counted(world):
    ticket = world.ticket()
    world.block(ticket, ago=timedelta(hours=3), lasted=REPAIR_GRACE - timedelta(seconds=1))

    report = world.report()

    assert report.interventions == 0
    assert report.blocks_self_repaired == 1


def test_a_block_that_outlived_repair_counts_under_its_recorded_kind(world):
    """Its RECORDED kind decides its cause — the assertion is unchanged.

    Read off the window rather than the report's breakdown: the headline is the
    attributable count and a block cannot be attributed, so the row is reported
    as `unattributable` instead of summed in. It is still classified, and
    classified by exactly this mapping.
    """
    ticket = world.ticket()
    world.block(
        ticket, ago=timedelta(hours=3), lasted=timedelta(hours=1), block_kind=BlockKind.HARNESS
    )

    assert _window_causes(world) == {InterventionCause.HARNESS: 1}
    assert world.report().interventions == 0, "not a person's, so not in the headline"


def test_a_parent_blocked_by_the_rollup_is_not_a_separate_intervention(world):
    ticket = world.ticket()
    world.block(ticket, ago=timedelta(hours=3), lasted=timedelta(hours=1), actor="rollup")

    assert world.report().interventions == 0


def test_a_block_with_its_own_card_is_counted_once(world):
    """The card is the person's record and the block is not counted a second time.

    This one reads the same through both: the approval IS attributable, so the
    pairing leaves exactly one row and it is in the headline. Asserted through
    the window as well, so a build that stopped pairing and merely stopped
    counting blocks would still be told apart.
    """
    ticket = world.ticket()
    world.block(ticket, ago=timedelta(hours=3), lasted=timedelta(hours=1))
    world.approval(ticket, ApprovalKind.BLOCK_DECISION, ago=timedelta(hours=3, seconds=-30))

    assert _causes(world.report()) == {InterventionCause.DECISION: 1}
    assert _window_causes(world) == {InterventionCause.DECISION: 1}


def test_an_open_block_without_a_recorded_kind_reads_the_ticket(world):
    """A still-open block with no kind in its payload reads the ticket's own kind.

    Unchanged mapping, read off the window — see `_window_causes`.
    """
    ticket = world.ticket(state=TicketState.BLOCKED, block_kind=BlockKind.WORK)
    world.block(ticket, ago=timedelta(hours=3), lasted=None)

    assert _window_causes(world) == {InterventionCause.WORK: 1}


def test_a_cleared_block_without_a_recorded_kind_says_so(world):
    """A cleared block with no kind says so rather than borrowing the ticket's.

    Unchanged mapping, read off the window — see `_window_causes`.
    """
    ticket = world.ticket(block_kind=BlockKind.WORK)
    world.block(ticket, ago=timedelta(hours=3), lasted=timedelta(hours=1))

    assert _window_causes(world) == {InterventionCause.UNRECORDED_BLOCK: 1}


def test_a_blocked_on_another_ticket_kind_is_not_a_persons(world):
    ticket = world.ticket()
    world.block(
        ticket, ago=timedelta(hours=3), lasted=timedelta(hours=1), block_kind=BlockKind.TICKETS
    )

    assert world.report().interventions == 0


def test_the_ratio_is_over_finished_tickets_and_absent_when_none_finished(world):
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE)
    world.approval(ticket, ApprovalKind.BLOCK_DECISION)

    assert world.report().per_finished_ticket is None

    world.ticket(state=TicketState.DONE, resolved_at=world.now - timedelta(hours=2))
    report = world.report()

    assert report.finished_tickets == 1
    assert report.per_finished_ticket == 2.0
    assert [(row.external_id, row.interventions) for row in report.top_tickets] == [
        (ticket.external_id, 2)
    ]
    assert sum(day.interventions for day in report.daily) == 2


def test_the_window_and_the_workspace_bound_the_count(world, db_session, tmp_path):
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE, ago=timedelta(days=10))
    other = Workspace(slug=f"im-{uuid4().hex[:8]}", name="other", repo_path=str(tmp_path))
    db_session.add(other)
    db_session.commit()
    elsewhere = World(db_session, other)
    elsewhere.approval(elsewhere.ticket(), ApprovalKind.WORKFLOW_GATE)

    assert world.report(days=7).interventions == 0
    assert world.report(days=30).interventions == 1


def test_an_unknown_workspace_is_refused_not_reported_as_zero(db_session):
    with pytest.raises(ValueError, match="No workspace"):
        intervention_report(db_session, workspace_slug="no-such-workspace")


def test_a_blocked_state_change_records_its_kind(world):
    ticket = world.ticket(state=TicketState.BLOCKED, block_kind=BlockKind.CONFLICT)

    assert state_change_payload(ticket, actor="workflow") == {
        "state": "blocked",
        "actor": "workflow",
        "block_kind": "conflict",
    }
    ticket.state = TicketState.IN_PROGRESS
    assert "block_kind" not in state_change_payload(ticket, actor="workflow")
