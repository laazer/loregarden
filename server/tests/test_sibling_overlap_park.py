"""Ordering, or failing that parking, a stage about to write files an in-flight sibling claims.

An overlap is ordered at dispatch: the ticket waits for the sibling and the
stage is held. Only a sibling whose edge is refused parks: Run anyway (approve)
arms the waiver like any park; Wait (reject) links the ticket to wait for the
sibling instead of blocking it.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors.pre_dispatch_checks import park_unless_fit_to_run
from loregarden.agents.plan_context import ARTIFACT_KIND as PLAN_KIND
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    DomainEvent,
    EventType,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketDependency,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.path_claim_enums import StageParkReason
from loregarden.services.approval_resolution import apply_park_resolution
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.preflight_ledger import PreflightLedger
from loregarden.services.sibling_overlap_order import RefusedOrder, unordered_overlaps
from loregarden.services.sibling_overlap_park import park_for_sibling_overlap
from loregarden.services.sibling_overlap_resolution import (
    WAIT_REFUSED_PREFIX,
    SiblingOverlapPark,
)
from loregarden.services.sibling_overlap_strands import (
    tickets_stranded_by_a_refused_overlap_wait,
)
from loregarden.services.ticket_dependencies import TicketDependencyService
from loregarden.services.workflow_state import set_stage_status
from loregarden.services.worktree_snapshot import read_tree
from loregarden.testing.factories import make_artifact, make_ticket
from sqlmodel import Session, select
from tests.worktree_helpers import make_repo

LAND = "server/loregarden/services/land_ticket.py"


@pytest.fixture(name="pair")
def pair_fixture(db_session: Session):
    """The seeded ticket and a sibling under one milestone, both planning LAND.

    The sibling is in progress (in flight); the ticket has a plan and no
    changed paths, so it is about to start writing.
    """
    ticket = db_session.exec(select(Ticket)).first()
    milestone = make_ticket(
        db_session,
        workspace_id=ticket.workspace_id,
        external_id="ms-overlap",
        work_item_type=WorkItemType.MILESTONE,
    )
    ticket.parent_ticket_id = milestone.id
    ticket.state = TicketState.IN_PROGRESS
    db_session.add(ticket)
    db_session.commit()
    sibling = make_ticket(
        db_session,
        workspace_id=ticket.workspace_id,
        external_id="sib-overlap",
        parent_ticket_id=milestone.id,
        state=TicketState.IN_PROGRESS,
    )
    _plan(db_session, ticket, [LAND])
    _plan(db_session, sibling, [f"{LAND} — the landing path", "server/other.py"])
    return ticket, sibling


@pytest.fixture(name="parked")
def parked_fixture(db_session: Session, pair):
    """The ticket's first stage parked on its overlap with the sibling, as if refused."""
    ticket, sibling = pair
    orch = OrchestrationService(db_session)
    orch.ensure_workflow_instance(ticket)
    _instance, stages = orch._resolve_stages(ticket)
    assert stages
    ticket.workflow_stage_key = stages[0].key
    db_session.add(ticket)
    db_session.commit()
    run = _run(db_session, ticket, stages[0].key)
    refused = [
        RefusedOrder(overlap=overlap, reason="refused for the test")
        for overlap in unordered_overlaps(db_session, ticket)
    ]
    approval = park_for_sibling_overlap(db_session, run=run, ticket=ticket, refused=refused)
    db_session.refresh(ticket)
    return ticket, sibling, approval


def _plan(session: Session, ticket: Ticket, files: list[str]) -> None:
    make_artifact(
        session,
        ticket_id=ticket.id,
        kind=PLAN_KIND,
        title="Plan",
        content={"approach": "x", "modules_touched": files},
    )


def _run(session: Session, ticket: Ticket, stage_key: str, *, waiver: str = "") -> AgentRun:
    run = AgentRun(
        run_code=f"r-{stage_key}-{waiver or 'none'}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key=stage_key,
        status=RunStatus.RUNNING,
        dispatch_waiver_approval_id=waiver,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _changed(session: Session, ticket: Ticket, *paths: str) -> None:
    session.add(
        AgentRun(
            run_code=f"changed-{ticket.external_id}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="backend_implementer",
            stage_key="implement",
            changed_paths_json=json.dumps(list(paths)),
            changed_paths_recorded_at=utcnow(),
        )
    )
    session.commit()


def _edges(session: Session, ticket: Ticket) -> set[str]:
    return set(
        session.exec(
            select(TicketDependency.depends_on_ticket_id).where(
                TicketDependency.ticket_id == ticket.id
            )
        ).all()
    )


# -- when to ask ------------------------------------------------------------


def test_a_ticket_about_to_write_beside_an_in_flight_sibling_is_asked(db_session, pair):
    ticket, sibling = pair

    [overlap] = unordered_overlaps(db_session, ticket)

    assert overlap.sibling.id == sibling.id
    assert [c.path for c in overlap.shared] == [LAND]


def test_a_sibling_still_in_the_backlog_is_not_asked_about(db_session, pair):
    """It will be asked when it starts, since this ticket is then in flight."""
    ticket, sibling = pair
    sibling.state = TicketState.BACKLOG
    db_session.add(sibling)
    db_session.commit()

    assert unordered_overlaps(db_session, ticket) == []


def test_a_ticket_that_has_already_written_is_not_asked(db_session, pair):
    """Ordering helps only before the first write; after it, the prompt warns."""
    ticket, _ = pair
    _changed(db_session, ticket, "server/elsewhere.py")

    assert unordered_overlaps(db_session, ticket) == []


@pytest.mark.parametrize("direction", ["ticket_waits", "sibling_waits"])
def test_tickets_already_ordered_either_way_are_not_asked(db_session, pair, direction):
    ticket, sibling = pair
    later, earlier = (ticket, sibling) if direction == "ticket_waits" else (sibling, ticket)
    TicketDependencyService(db_session).add_dependency(later.id, earlier.id)

    assert unordered_overlaps(db_session, ticket) == []


def test_a_sibling_answered_run_anyway_is_not_asked_about_again(db_session, parked):
    ticket, _, approval = parked
    with mock.patch("loregarden.services.orchestration_resume.schedule_orchestration"):
        ApprovalService(db_session).resolve(approval.id, approved=True)

    assert unordered_overlaps(db_session, ticket) == []


# -- the park ---------------------------------------------------------------


def test_the_park_says_why_and_whom_rejecting_would_wait_for(parked):
    ticket, sibling, approval = parked

    assert approval.kind is ApprovalKind.STAGE_PARK
    assert approval.tool_name == StageParkReason.SIBLING_OVERLAP
    payload = SiblingOverlapPark.model_validate_json(approval.tool_input_json)
    assert payload.sibling_ids == [sibling.id]
    assert payload.sibling_external_ids == [sibling.external_id]
    assert LAND in approval.impact
    assert "refused for the test" in approval.impact
    assert ticket.workflow_stage_status == StageStatus.AWAITING


# -- the answer -------------------------------------------------------------


def test_wait_links_the_ticket_to_the_sibling_and_requeues_the_stage(db_session, parked):
    ticket, sibling, approval = parked

    with mock.patch("loregarden.services.orchestration_resume.schedule_orchestration") as scheduled:
        ApprovalService(db_session).resolve(approval.id, approved=False)

    db_session.refresh(ticket)
    assert _edges(db_session, ticket) == {sibling.id}
    assert ticket.workflow_stage_status == StageStatus.PENDING
    assert ticket.blocking_issues == ""
    # Resumed, so the dependency hold records the wait rather than nothing doing so.
    assert scheduled.called


def test_run_anyway_arms_the_waiver_and_links_nothing(db_session, parked):
    ticket, _, approval = parked

    with mock.patch("loregarden.services.orchestration_resume.schedule_orchestration"):
        ApprovalService(db_session).resolve(approval.id, approved=True)

    db_session.refresh(ticket)
    assert ticket.dispatch_waiver_approval_id == approval.id
    assert _edges(db_session, ticket) == set()


def test_ignoring_the_card_orders_nothing(db_session, parked):
    """Ignore dismisses a stale card; linking edges for it would order work nobody chose."""
    ticket, _, approval = parked
    approval.status = ApprovalStatus.IGNORED
    db_session.add(approval)
    db_session.commit()
    orch = OrchestrationService(db_session)

    resumed = apply_park_resolution(
        db_session, orch, ticket, approval, approved=False, response_text="stale"
    )

    db_session.refresh(ticket)
    assert not resumed
    assert _edges(db_session, ticket) == set()
    assert ticket.workflow_stage_status == StageStatus.BLOCKED


def test_wait_on_a_sibling_already_waiting_for_the_ticket_lets_it_go_first(db_session, parked):
    """Both siblings parked on each other and both answered Wait: the second goes first.

    Linking the reverse edge would close a loop; blocking instead left one
    ticket blocked and the other waiting for it to land (2848/2849, 12-01).
    """
    ticket, sibling, approval = parked
    TicketDependencyService(db_session).add_dependency(sibling.id, ticket.id)

    with mock.patch("loregarden.services.orchestration_resume.schedule_orchestration") as scheduled:
        ApprovalService(db_session).resolve(approval.id, approved=False)

    db_session.refresh(ticket)
    assert _edges(db_session, ticket) == set()
    assert ticket.workflow_stage_status == StageStatus.PENDING
    assert ticket.blocking_issues == ""
    assert scheduled.called
    assert tickets_stranded_by_a_refused_overlap_wait(db_session) == []


def test_a_sibling_waiting_through_its_child_counts_as_waiting(db_session, parked):
    """A parent waits for its children, so a sibling whose child waits for the ticket waits too."""
    ticket, sibling, approval = parked
    child = make_ticket(
        db_session,
        workspace_id=ticket.workspace_id,
        external_id="sib-overlap-child",
        parent_ticket_id=sibling.id,
    )
    TicketDependencyService(db_session).add_dependency(child.id, ticket.id)

    with mock.patch("loregarden.services.orchestration_resume.schedule_orchestration"):
        ApprovalService(db_session).resolve(approval.id, approved=False)

    db_session.refresh(ticket)
    assert _edges(db_session, ticket) == set()
    assert ticket.workflow_stage_status == StageStatus.PENDING


def test_wait_links_only_the_siblings_not_already_waiting(db_session, parked):
    ticket, sibling, approval = parked
    other = make_ticket(
        db_session,
        workspace_id=ticket.workspace_id,
        external_id="sib-overlap-2",
        parent_ticket_id=sibling.parent_ticket_id,
        state=TicketState.IN_PROGRESS,
    )
    TicketDependencyService(db_session).add_dependency(sibling.id, ticket.id)
    approval.tool_input_json = SiblingOverlapPark(
        sibling_ids=[sibling.id, other.id],
        sibling_external_ids=[sibling.external_id, other.external_id],
    ).model_dump_json()
    db_session.add(approval)
    db_session.commit()

    with mock.patch("loregarden.services.orchestration_resume.schedule_orchestration"):
        ApprovalService(db_session).resolve(approval.id, approved=False)

    db_session.refresh(ticket)
    assert _edges(db_session, ticket) == {other.id}
    assert ticket.workflow_stage_status == StageStatus.PENDING


def test_a_ticket_blocked_on_a_refused_wait_is_reported(db_session, parked):
    ticket, _, _ = parked
    ticket.blocking_issues = f"{WAIT_REFUSED_PREFIX} sib-overlap already waits for it"
    db_session.add(ticket)
    db_session.commit()

    violations = tickets_stranded_by_a_refused_overlap_wait(db_session)

    assert [v.subject_id for v in violations] == [ticket.id]


# -- at dispatch ------------------------------------------------------------


@pytest.fixture(name="dispatch")
def dispatch_fixture(db_session: Session, pair, tmp_path):
    ticket, _sibling = pair
    repo: Path = make_repo(tmp_path)
    workspace = db_session.get(Workspace, ticket.workspace_id)
    workspace.repo_path = str(repo)
    db_session.add(workspace)
    db_session.commit()
    stage_key = ticket.workflow_stage_key or "implement"

    def check(*, waiver: str = "") -> AgentRun | None:
        run = _run(db_session, ticket, stage_key, waiver=waiver)
        return park_unless_fit_to_run(
            db_session,
            OrchestrationService(db_session),
            run,
            ticket,
            workspace,
            repo_root=repo,
            before=read_tree(repo),
            ledger=PreflightLedger(),
        )

    return ticket, check


def test_dispatch_orders_the_ticket_after_the_sibling_and_holds_it(db_session, dispatch):
    """Not parked: the ticket waits for the in-flight sibling, its stage held PENDING."""
    ticket, check = dispatch
    sibling = db_session.exec(select(Ticket).where(Ticket.external_id == "sib-overlap")).one()
    _stage_running(db_session, ticket)

    held = check()

    assert held is not None and held.status is RunStatus.CANCELLED
    assert _edges(db_session, ticket) == {sibling.id}
    assert _parks(db_session, ticket) == []
    db_session.refresh(ticket)
    assert ticket.workflow_stage_status == StageStatus.PENDING
    assert _decisions(db_session, ticket) >= {
        OrchestratorDecision.ORDERED_AFTER_OVERLAPPING_SIBLING.value,
        OrchestratorDecision.HELD_ON_PREREQUISITES.value,
    }


def test_dispatch_parks_a_sibling_whose_edge_is_refused(db_session, dispatch):
    ticket, check = dispatch

    with mock.patch.object(
        TicketDependencyService, "add_dependency", side_effect=ValueError("no edge here")
    ):
        parked = check()

    assert parked is not None and parked.status is RunStatus.CANCELLED
    [approval] = _parks(db_session, ticket)
    assert approval.tool_name == StageParkReason.SIBLING_OVERLAP
    assert "no edge here" in approval.impact


def test_a_waived_dispatch_is_neither_ordered_nor_parked(db_session, dispatch):
    ticket, check = dispatch

    assert check(waiver="appr-run-anyway") is None
    assert _edges(db_session, ticket) == set()


def test_a_failing_overlap_check_lets_the_stage_run_and_logs(dispatch, caplog):
    _, check = dispatch

    with mock.patch(
        "loregarden.agents.executors.pre_dispatch_checks.order_after_overlapping_siblings",
        side_effect=RuntimeError("boom"),
    ):
        assert check() is None

    # Logged with its traceback, so the skipped check is visible.
    assert any(r.levelname == "ERROR" and r.exc_info for r in caplog.records)


def _stage_running(session: Session, ticket: Ticket) -> None:
    """Where `start_run` leaves a dispatched stage, so the hold has a status to move."""
    orch = OrchestrationService(session)
    orch.ensure_workflow_instance(ticket)
    instance, stages = orch._resolve_stages(ticket)
    # The key the `dispatch` fixture's runs carry: it read an empty cursor.
    stage_key = "implement"
    ticket.workflow_stage_key = stage_key
    set_stage_status(ticket, instance, stages, stage_key, StageStatus.RUNNING)
    session.add(instance)
    session.add(ticket)
    session.commit()
    assert ticket.workflow_stage_status == StageStatus.RUNNING


def _parks(session: Session, ticket: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.kind == ApprovalKind.STAGE_PARK
            )
        ).all()
    )


def _decisions(session: Session, ticket: Ticket) -> set[str]:
    rows = session.exec(
        select(DomainEvent).where(
            DomainEvent.ticket_id == ticket.id,
            DomainEvent.type == EventType.ORCHESTRATOR_DECISION,
        )
    ).all()
    return {json.loads(row.payload_json)["decision"] for row in rows}
