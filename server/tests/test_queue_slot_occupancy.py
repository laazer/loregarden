"""What a slot reports, and when it lets go.

Two ways the board lied about a slot. A run that finished without its slot
being released left the lane pinned to a terminal run forever, so slot 1 read
"succeeded" and nothing could ever start there again. And a lane held by an
orchestration was keyed on `current_run_id`, which a lane never sets, so an
occupied slot drew as "Available" and offered to start a second ticket in it.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    ExternalHarness,
    InvariantReentry,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    QueuePosition,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.capacity.capacity_line import (
    OrchestrationLeaseKeepAlive,
    holding_orchestration_lease,
)
from loregarden.services.child_run_wait import await_child_run
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.parallel_queue import ParallelQueueService
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.queue_slot_claims import RESERVATION_GRACE
from loregarden.services.queue_status import build_queue_status
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.runs.run_concurrency import (
    ORCHESTRATION_LEASE,
    OrchestrationAlreadyRunning,
    find_active_orchestration_run,
)
from loregarden.services.runs.run_service import settle_expired_orchestration_leases
from sqlmodel import Session, select
from tests.factories import make_runnable

EXPIRED = ORCHESTRATION_LEASE + timedelta(minutes=5)
DEAD_OCCUPANT_INVARIANT = "dead_orchestration_occupants_do_not_hold_lanes"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    ws = Workspace(slug="proj", name="proj", repo_path=".")
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _ticket(session: Session, workspace_id: str, code: str) -> Ticket:
    ticket = Ticket(external_id=code, workspace_id=workspace_id, title=f"Ticket {code}")
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    # A leaf with no acceptance criteria is held at every work driver
    # (lg-work-model-2853 AC1), and this suite is about lane dispatch, not
    # about the hold, so its tickets say they are runnable work.
    make_runnable(session, ticket)
    return ticket


def _run(session: Session, ticket: Ticket, code: str, **kwargs) -> AgentRun:
    run = AgentRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
        **kwargs,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _orch(session: Session, ticket: Ticket, code: str, **kwargs) -> OrchestrationRun:
    orch_run = OrchestrationRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        **kwargs,
    )
    session.add(orch_run)
    session.commit()
    session.refresh(orch_run)
    return orch_run


def _occupy(session: Session, slot_number: int, **held) -> AgentSlot:
    """Pin a slot to whatever `held` names, as a leaked release would leave it.

    The claim is stamped stale by default, because a real one always is: both
    writers (`claim_free_slot` and the orphan heal) set `assigned_at`, and the
    residue these tests describe is a claim made and then abandoned. Leaving the
    column null made the fixture ask a different question — "may a claim with no
    time on it be taken?" — which lg-milestone-that-775 answers *no* (AC6, the
    stricter of the two hand-written predicates). Pass `assigned_at=` to ask
    that question on purpose; see
    `test_queue_lanes.py::test_reconcile_does_not_reclaim_a_ghost_whose_claim_has_no_time_on_it`.
    """
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot_number)).one()
    slot.is_available = False
    slot.assigned_at = datetime.now(timezone.utc) - RESERVATION_GRACE - timedelta(seconds=1)
    for field, value in held.items():
        setattr(slot, field, value)
    session.add(slot)
    session.commit()
    session.refresh(slot)
    return slot


def _lanes(session: Session) -> QueueLaneService:
    service = QueueLaneService(session, max_concurrent=3)
    service.slots.initialize_slots()
    return service


def test_a_slot_pinned_to_a_finished_run_is_reclaimed(session, workspace):
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    run = _run(session, ticket, "run_done", status=RunStatus.SUCCEEDED)
    _occupy(session, 1, current_run_id=run.id)

    assert lanes.reconcile_lanes() == [1]

    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 1)).one()
    assert slot.is_available
    assert slot.current_run_id is None


def test_a_slot_running_a_live_run_is_left_alone(session, workspace):
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    run = _run(session, ticket, "run_live", status=RunStatus.RUNNING)
    _occupy(session, 1, current_run_id=run.id)

    assert lanes.reconcile_lanes() == []
    assert not session.exec(select(AgentSlot).where(AgentSlot.slot_number == 1)).one().is_available


def test_a_lane_whose_orchestration_finished_is_reclaimed(session, workspace):
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    orch_run = _orch(session, ticket, "orch_done", status=OrchestrationRunStatus.SUCCEEDED)
    _occupy(session, 2, current_orchestration_run_id=orch_run.id)

    assert lanes.reconcile_lanes() == [2]

    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 2)).one()
    assert slot.is_available
    assert slot.current_orchestration_run_id is None


def test_reclaiming_a_lane_starts_what_was_queued_behind_it(session, workspace):
    lanes = _lanes(session)
    finished = _ticket(session, workspace.id, "T-1")
    orch_run = _orch(session, finished, "orch_done", status=OrchestrationRunStatus.FAILED)
    _occupy(session, 1, current_orchestration_run_id=orch_run.id)

    waiting_ticket = _ticket(session, workspace.id, "T-2")
    waiting = QueuedRun(
        workspace_id=workspace.id,
        ticket_id=waiting_ticket.id,
        slot_number=1,
        position=1,
        status=QueuePosition.QUEUED,
    )
    session.add(waiting)
    session.commit()

    started = _orch(session, waiting_ticket, "orch_next")
    lanes.dispatcher = SimpleNamespace(
        dispatch_orchestration=lambda ticket, **kwargs: started,
        dispatch_stage=lambda ticket, entry: None,
    )

    assert lanes.reconcile_lanes() == [1]
    session.refresh(waiting)
    assert waiting.status == QueuePosition.ACTIVE


@pytest.mark.asyncio
async def test_the_board_never_reports_a_finished_run_as_running(session, workspace):
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    run = _run(session, ticket, "run_done", status=RunStatus.SUCCEEDED)
    _occupy(session, 1, current_run_id=run.id)

    status = build_queue_status(session)

    assert status["active_runs"] == []
    assert [lane["running"] for lane in status["lanes"]] == [None, None, None]
    assert lanes.waiting_in_lane(1) == []


@pytest.mark.asyncio
async def test_a_lane_running_a_ticket_is_reported_as_busy(session, workspace):
    _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    orch_run = _orch(session, ticket, "orch_live", status=OrchestrationRunStatus.RUNNING)
    _run(session, ticket, "run_stage", status=RunStatus.RUNNING, orchestration_run_id=orch_run.id)
    _occupy(session, 1, current_orchestration_run_id=orch_run.id)

    status = build_queue_status(session)

    lane = next(lane for lane in status["lanes"] if lane["slot_number"] == 1)
    assert lane["running"] is not None
    assert lane["running"]["ticket_id"] == ticket.id
    assert lane["running"]["ticket_title"] == "Ticket T-1"
    assert lane["running"]["stage_key"] == "implement"
    assert lane["running"]["status"] == "running"


@pytest.mark.asyncio
async def test_a_lane_between_stages_still_reads_as_running(session, workspace):
    """The slot is held for the whole ticket, so the last stage's status is not the lane's."""
    _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    orch_run = _orch(session, ticket, "orch_live", status=OrchestrationRunStatus.RUNNING)
    _run(
        session,
        ticket,
        "run_stage",
        status=RunStatus.SUCCEEDED,
        orchestration_run_id=orch_run.id,
    )
    _occupy(session, 1, current_orchestration_run_id=orch_run.id)

    status = build_queue_status(session)

    lane = next(lane for lane in status["lanes"] if lane["slot_number"] == 1)
    assert lane["running"]["status"] == "running"
    # No agent median can measure a whole pipeline, so the card says unknown
    # rather than drawing a bar against one stage's history.
    assert lane["running"]["estimated_duration_seconds"] is None


def test_a_slot_marked_busy_but_holding_nothing_is_reclaimed(session, workspace):
    lanes = _lanes(session)
    _occupy(session, 3)

    assert lanes.reconcile_lanes() == [3]
    assert session.exec(select(AgentSlot).where(AgentSlot.slot_number == 3)).one().is_available


def test_reconcile_leaves_untouched_pools_alone(session, workspace):
    lanes = _lanes(session)
    assert lanes.reconcile_lanes() == []
    assert all(slot.is_available for slot in session.exec(select(AgentSlot)).all())


def _lane_entry(session: Session, ticket: Ticket, slot_number: int, **kwargs) -> QueuedRun:
    """A ticket waiting in a lane: no run of its own until the lane starts one."""
    entry = QueuedRun(
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        slot_number=slot_number,
        position=1,
        **{"status": QueuePosition.QUEUED, **kwargs},
    )
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def test_the_shared_queue_does_not_promote_lane_entries(session, workspace):
    """A lane entry names a ticket, not a run — promoting it starts nothing."""
    queue = ParallelQueueService(session, max_concurrent=3)
    queue.initialize_slots()
    ticket = _ticket(session, workspace.id, "T-1")
    entry = _lane_entry(session, ticket, 2)

    assert queue.promote_from_queue_sync() is None

    session.refresh(entry)
    assert entry.status == QueuePosition.QUEUED
    assert all(slot.is_available for slot in session.exec(select(AgentSlot)).all())


def test_promotion_leaves_lane_positions_alone(session, workspace):
    """Lane positions are per lane; the shared line must not renumber them."""
    queue = ParallelQueueService(session, max_concurrent=3)
    queue.initialize_slots()
    ticket = _ticket(session, workspace.id, "T-1")
    entry = _lane_entry(session, ticket, 2)
    entry.position = 4
    session.add(entry)
    session.commit()

    waiting_run = _run(session, ticket, "run_waiting", status=RunStatus.QUEUED)
    _lane_entry(session, ticket, 1, run_id=waiting_run.id)

    # Promotion dispatches for real, which would branch and launch an agent.
    with patch("loregarden.services.runs.run_service.schedule_agent_run"):
        queue.promote_from_queue_sync()

    session.refresh(entry)
    assert entry.position == 4


def test_a_lane_entry_started_by_nothing_goes_back_in_line(session, workspace):
    """The residue of a stolen entry: slot claimed, ticket gone from its lane."""
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    entry = _lane_entry(session, ticket, 2, status=QueuePosition.PROMOTED)
    _occupy(session, 2)

    started = _orch(session, ticket, "orch_next")
    lanes.dispatcher = SimpleNamespace(
        dispatch_orchestration=lambda ticket, **kwargs: started,
        dispatch_stage=lambda ticket, entry: None,
    )

    assert lanes.reconcile_lanes() == [2]

    session.refresh(entry)
    assert entry.status == QueuePosition.ACTIVE
    assert entry.orchestration_run_id == started.id


def test_a_lane_entry_that_is_genuinely_running_is_left_alone(session, workspace):
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-1")
    orch_run = _orch(session, ticket, "orch_live", status=OrchestrationRunStatus.RUNNING)
    entry = _lane_entry(
        session,
        ticket,
        1,
        status=QueuePosition.ACTIVE,
        orchestration_run_id=orch_run.id,
    )
    _occupy(session, 1, current_orchestration_run_id=orch_run.id)

    assert lanes.reconcile_lanes() == []

    session.refresh(entry)
    assert entry.status == QueuePosition.ACTIVE


def test_an_orphaned_live_orchestration_claims_a_free_slot(session, workspace):
    """Bypass residue: work is running, every lane reads Available."""
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-orphan")
    orch_run = _orch(session, ticket, "orch_orphan", status=OrchestrationRunStatus.RUNNING)

    assert lanes.reconcile_lanes() == []

    slot = session.exec(
        select(AgentSlot).where(AgentSlot.current_orchestration_run_id == orch_run.id)
    ).one()
    assert slot.is_available is False
    assert slot.slot_number == 1


def test_nested_child_orchestrations_do_not_claim_extra_slots(session, workspace):
    """Parent lane covers the tree; children must not empty the pool."""
    lanes = _lanes(session)
    parent = _ticket(session, workspace.id, "T-parent")
    child = _ticket(session, workspace.id, "T-child")
    child.parent_ticket_id = parent.id
    session.add(child)
    session.commit()

    parent_orch = _orch(session, parent, "orch_parent", status=OrchestrationRunStatus.RUNNING)
    child_orch = _orch(session, child, "orch_child", status=OrchestrationRunStatus.RUNNING)
    _occupy(session, 1, current_orchestration_run_id=parent_orch.id)

    assert lanes.reconcile_lanes() == []

    held = {
        slot.current_orchestration_run_id
        for slot in session.exec(select(AgentSlot)).all()
        if slot.current_orchestration_run_id
    }
    assert held == {parent_orch.id}
    assert child_orch.id not in held
    free = session.exec(select(AgentSlot).where(AgentSlot.is_available == True)).all()  # noqa: E712
    assert len(free) == 2


def test_nested_slot_claims_are_released_when_ancestor_holds_a_lane(session, workspace):
    """Heal the overclaim: child slots free once the parent already has one."""
    lanes = _lanes(session)
    parent = _ticket(session, workspace.id, "T-parent")
    child = _ticket(session, workspace.id, "T-child")
    grandchild = _ticket(session, workspace.id, "T-grand")
    child.parent_ticket_id = parent.id
    grandchild.parent_ticket_id = child.id
    session.add(child)
    session.add(grandchild)
    session.commit()

    parent_orch = _orch(session, parent, "orch_parent", status=OrchestrationRunStatus.RUNNING)
    child_orch = _orch(session, child, "orch_child", status=OrchestrationRunStatus.RUNNING)
    grand_orch = _orch(session, grandchild, "orch_grand", status=OrchestrationRunStatus.RUNNING)
    _occupy(session, 1, current_orchestration_run_id=parent_orch.id)
    _occupy(session, 2, current_orchestration_run_id=child_orch.id)
    grand_run = _run(session, grandchild, "run_grand", status=RunStatus.RUNNING)
    _occupy(session, 3, current_orchestration_run_id=grand_orch.id, current_run_id=grand_run.id)

    freed = lanes.reconcile_lanes()
    assert set(freed) == {2, 3}

    slot1 = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 1)).one()
    slot2 = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 2)).one()
    slot3 = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 3)).one()
    assert slot1.current_orchestration_run_id == parent_orch.id
    assert slot1.is_available is False
    assert slot2.is_available is True
    assert slot2.current_orchestration_run_id is None
    assert slot3.is_available is True
    assert slot3.current_orchestration_run_id is None
    assert (slot3.current_run_id, slot3.assigned_at) == (None, None), "a freed slot names no one"


def test_a_slot_release_survives_a_failing_completion_tail(session, workspace):
    """The tail is best-effort; the slot it holds is not the tail's to keep."""
    from loregarden.services.orchestration import OrchestrationService

    ticket = _ticket(session, workspace.id, "T-1")
    run = _run(session, ticket, "run_live", status=RunStatus.RUNNING)
    ParallelQueueService(session, max_concurrent=3).initialize_slots()
    _occupy(session, 1, current_run_id=run.id)

    with patch(
        "loregarden.services.orchestration.complete_run_tail",
        side_effect=RuntimeError("artifact refresh blew up"),
    ):
        OrchestrationService(session).complete_run(run, status=RunStatus.SUCCEEDED)

    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 1)).one()
    assert slot.is_available
    assert slot.current_run_id is None


def _awaiting(session: Session, ticket: Ticket, *, stage_key: str = "gate") -> Ticket:
    ticket.workflow_stage_key = stage_key
    ticket.workflow_stage_status = StageStatus.AWAITING
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _finished_child(
    session: Session,
    ticket: Ticket,
    orch: OrchestrationRun,
    *,
    run_code: str,
    finished_ago: timedelta,
    status: RunStatus = RunStatus.SUCCEEDED,
) -> AgentRun:
    now = datetime.now(timezone.utc)
    return _run(
        session,
        ticket,
        run_code,
        status=status,
        orchestration_run_id=orch.id,
        started_at=now - finished_ago - timedelta(minutes=1),
        finished_at=now - finished_ago,
    )


def _person_wait(
    session: Session,
    workspace: Workspace,
    *,
    code: str,
    orch_status: OrchestrationRunStatus = OrchestrationRunStatus.RUNNING,
    orch_code: str = "orch_wait",
    agent_status: RunStatus = RunStatus.SUCCEEDED,
    slot_number: int = 1,
) -> tuple[Ticket, OrchestrationRun, AgentSlot]:
    """Stuck shape 1: stage AWAITING, every subtree agent terminal, orch still live."""
    ticket = _awaiting(session, _ticket(session, workspace.id, code))
    now = datetime.now(timezone.utc)
    orch = _orch(
        session,
        ticket,
        orch_code,
        status=orch_status,
        started_at=now - timedelta(minutes=2),
        last_seen_at=now,
    )
    _finished_child(
        session,
        ticket,
        orch,
        run_code=f"run_{code}",
        finished_ago=timedelta(seconds=5),
        status=agent_status,
    )
    slot = _occupy(session, slot_number, current_orchestration_run_id=orch.id)
    session.refresh(orch)
    assert orch.status in (
        OrchestrationRunStatus.QUEUED,
        OrchestrationRunStatus.RUNNING,
    ), "the stuck shape is an orchestration the owner never marked terminal"
    return ticket, orch, slot


def _idle_after_finish(
    session: Session,
    workspace: Workspace,
    *,
    code: str,
    stage_key: str = "implement",
    stage_status: StageStatus = StageStatus.RUNNING,
    finished_ago: timedelta,
    last_seen_ago: timedelta | None = timedelta(seconds=1),
    slot_number: int = 1,
    orch_code: str = "orch_idle",
    orch_status: OrchestrationRunStatus = OrchestrationRunStatus.RUNNING,
) -> tuple[Ticket, OrchestrationRun, AgentSlot]:
    """Stuck shape 2: latest subtree agent terminal, nothing unfinished next."""
    ticket = _ticket(session, workspace.id, code)
    ticket.workflow_stage_key = stage_key
    ticket.workflow_stage_status = stage_status
    session.add(ticket)
    session.commit()
    now = datetime.now(timezone.utc)
    orch = _orch(
        session,
        ticket,
        orch_code,
        status=orch_status,
        started_at=now - finished_ago - timedelta(minutes=1),
        last_seen_at=None if last_seen_ago is None else now - last_seen_ago,
    )
    _finished_child(
        session,
        ticket,
        orch,
        run_code=f"run_{code}",
        finished_ago=finished_ago,
    )
    slot = _occupy(session, slot_number, current_orchestration_run_id=orch.id)
    session.refresh(orch)
    assert orch.status in (
        OrchestrationRunStatus.QUEUED,
        OrchestrationRunStatus.RUNNING,
    ), "the stuck shape is an orchestration the owner never marked terminal"
    return ticket, orch, slot


def _slot(session: Session, number: int) -> AgentSlot:
    return session.exec(select(AgentSlot).where(AgentSlot.slot_number == number)).one()


# ---- person-wait after every agent finished ----------------------------
# AC1 / prevention: the occupancy helper refuses this shape, and the next
# sweep frees the slot while the leftover run is still QUEUED or RUNNING.


def test_person_wait_with_terminal_agents_does_not_hold_a_live_slot(session, workspace):
    """Prevention: AWAITING plus terminal agents is not live occupancy."""
    lanes = _lanes(session)
    _ticket_row, orch, slot = _person_wait(session, workspace, code="T-wait")
    queue = lanes.slots

    assert queue._occupant_is_live(slot, None) is False
    assert orch.status is OrchestrationRunStatus.RUNNING

    assert queue.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available
    assert slot.current_orchestration_run_id is None


def test_person_wait_on_a_queued_orchestration_frees_on_the_next_sweep(session, workspace):
    """QUEUED is a LIVE status, not proof of life, same as RUNNING."""
    lanes = _lanes(session)
    _ticket_row, orch, slot = _person_wait(
        session,
        workspace,
        code="T-queued-wait",
        orch_status=OrchestrationRunStatus.QUEUED,
        orch_code="orch_queued_wait",
    )

    assert orch.status is OrchestrationRunStatus.QUEUED
    assert lanes.slots.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available


def test_person_wait_after_a_failed_agent_still_frees_the_slot(session, workspace):
    """FAILED is outside UNFINISHED_RUN_STATUSES, same as SUCCEEDED."""
    lanes = _lanes(session)
    _person_wait(
        session,
        workspace,
        code="T-failed-wait",
        agent_status=RunStatus.FAILED,
        orch_code="orch_failed_wait",
    )

    assert lanes.slots.reconcile_slots() == [1]


def test_person_wait_after_a_cancelled_agent_still_frees_the_slot(session, workspace):
    """Mutation: treating only SUCCEEDED as terminal leaves a cancelled wait stuck."""
    lanes = _lanes(session)
    _person_wait(
        session,
        workspace,
        code="T-cancelled-wait",
        agent_status=RunStatus.CANCELLED,
        orch_code="orch_cancelled_wait",
    )

    assert lanes.slots.reconcile_slots() == [1]


def test_person_wait_is_not_failed_by_the_lease_sweep_while_the_lease_is_fresh(session, workspace):
    """Person-wait leftover closes SUCCEEDED on occupancy reclaim, not FAILED by lease."""
    lanes = _lanes(session)
    _ticket_row, orch, _slot_row = _person_wait(
        session, workspace, code="T-wait-lease-fresh", orch_code="orch_wait_fresh"
    )

    assert settle_expired_orchestration_leases(session) == []
    session.refresh(orch)
    assert orch.status is OrchestrationRunStatus.RUNNING
    lanes.reconcile_lanes()
    session.refresh(orch)
    assert orch.status is OrchestrationRunStatus.SUCCEEDED


def test_the_board_does_not_draw_a_person_wait_as_running(session, workspace):
    """get_active_runs uses the same occupancy predicate as the sweep."""
    _lanes(session)
    _person_wait(session, workspace, code="T-board-wait", orch_code="orch_board_wait")

    status = build_queue_status(session)

    assert status["active_runs"] == []
    lane = next(lane for lane in status["lanes"] if lane["slot_number"] == 1)
    assert lane["running"] is None


@pytest.mark.parametrize(
    "live_status",
    [RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION],
)
def test_person_wait_keeps_the_slot_while_any_subtree_agent_is_unfinished(
    session, workspace, live_status
):
    """Mutation: classifying AWAITING alone as person-wait frees a live agent."""
    lanes = _lanes(session)
    ticket = _awaiting(session, _ticket(session, workspace.id, "T-perm"))
    orch = _orch(
        session,
        ticket,
        "orch_perm",
        status=OrchestrationRunStatus.RUNNING,
        last_seen_at=datetime.now(timezone.utc),
    )
    _run(
        session,
        ticket,
        "run_perm",
        status=live_status,
        orchestration_run_id=orch.id,
    )
    _occupy(session, 1, current_orchestration_run_id=orch.id)

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).is_available is False
    session.refresh(orch)
    assert orch.status is OrchestrationRunStatus.RUNNING


def test_a_cli_question_wait_with_an_unfinished_agent_keeps_the_slot(session, workspace):
    """CLI-question pause writes AWAITING while the agent is AWAITING_PERMISSION."""
    lanes = _lanes(session)
    ticket = _awaiting(session, _ticket(session, workspace.id, "T-cli"), stage_key="implement")
    orch = _orch(session, ticket, "orch_cli", status=OrchestrationRunStatus.RUNNING)
    _run(
        session,
        ticket,
        "run_cli",
        status=RunStatus.AWAITING_PERMISSION,
        orchestration_run_id=orch.id,
    )
    _occupy(session, 1, current_orchestration_run_id=orch.id)

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).current_orchestration_run_id == orch.id


def test_a_parent_awaiting_with_an_unfinished_nested_agent_keeps_the_slot(session, workspace):
    """Subtree unfinished work vetoes person-wait, not only the parent's own runs."""
    lanes = _lanes(session)
    parent = _awaiting(session, _ticket(session, workspace.id, "T-parent-wait"))
    child = _ticket(session, workspace.id, "T-child-wait")
    child.parent_ticket_id = parent.id
    session.add(child)
    session.commit()
    parent_orch = _orch(session, parent, "orch_parent_wait", status=OrchestrationRunStatus.RUNNING)
    child_orch = _orch(session, child, "orch_child_wait", status=OrchestrationRunStatus.RUNNING)
    _finished_child(
        session,
        parent,
        parent_orch,
        run_code="run_parent_done",
        finished_ago=timedelta(seconds=5),
    )
    _run(
        session,
        child,
        "run_child_live",
        status=RunStatus.RUNNING,
        orchestration_run_id=child_orch.id,
    )
    _occupy(session, 1, current_orchestration_run_id=parent_orch.id)

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).is_available is False


def test_a_repair_hold_keeps_a_person_wait_slot(session, workspace):
    """Repair holds still win: the census keep-case the occupancy helper must not steal."""
    lanes = _lanes(session)
    ticket, orch, _slot_row = _person_wait(session, workspace, code="T-hold", orch_code="orch_hold")
    session.add(
        QueuedRun(
            workspace_id=workspace.id,
            ticket_id=ticket.id,
            slot_number=1,
            position=1,
            status=QueuePosition.REPAIRING,
            orchestration_run_id=orch.id,
        )
    )
    session.commit()

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).is_available is False


# ---- leftover person-wait run closes so resume can start ----------------


def test_person_wait_reclaim_closes_the_leftover_run_succeeded(session, workspace):
    """AC4: find_active_orchestration_run returns None without a hand complete."""
    lanes = _lanes(session)
    ticket, orch, _slot_row = _person_wait(
        session, workspace, code="T-close", orch_code="orch_close"
    )

    assert find_active_orchestration_run(session, ticket.id) is not None
    lanes.reconcile_lanes()

    session.refresh(orch)
    assert orch.status is OrchestrationRunStatus.SUCCEEDED
    assert find_active_orchestration_run(session, ticket.id) is None


def test_person_wait_reclaim_on_a_blocked_ticket_closes_blocked(session, workspace):
    """complete_orchestration remaps SUCCEEDED over a blocked ticket to BLOCKED."""
    lanes = _lanes(session)
    ticket, orch, _slot_row = _person_wait(
        session, workspace, code="T-blocked-wait", orch_code="orch_blocked_wait"
    )
    ticket.state = TicketState.BLOCKED
    ticket.blocking_issues = "needs a person"
    session.add(ticket)
    session.commit()

    lanes.reconcile_lanes()

    session.refresh(orch)
    assert orch.status is OrchestrationRunStatus.BLOCKED
    assert find_active_orchestration_run(session, ticket.id) is None


def test_releasing_a_reclaimed_person_wait_does_not_free_a_rebound_slot(session, workspace):
    """Release is keyed by orchestration id; a later occupant keeps the lane."""
    lanes = _lanes(session)
    _ticket_a, orch_a, _slot_row = _person_wait(
        session, workspace, code="T-rebound-a", orch_code="orch_rebound_a"
    )
    assert lanes.reconcile_lanes() == [1]
    assert _slot(session, 1).is_available

    ticket_b = _ticket(session, workspace.id, "T-rebound-b")
    orch_b = _orch(session, ticket_b, "orch_rebound_b", status=OrchestrationRunStatus.RUNNING)
    _run(
        session,
        ticket_b,
        "run_rebound_b",
        status=RunStatus.RUNNING,
        orchestration_run_id=orch_b.id,
    )
    rebound = _occupy(session, 1, current_orchestration_run_id=orch_b.id)

    lanes.on_orchestration_complete(orch_a.id)

    session.refresh(rebound)
    assert rebound.is_available is False
    assert rebound.current_orchestration_run_id == orch_b.id


def test_reconcile_lanes_repairs_an_existing_person_wait_slot(session, workspace):
    """AC9: existing stuck slots are the same sweep after the predicate change."""
    lanes = _lanes(session)
    _person_wait(session, workspace, code="T-lane-wait", orch_code="orch_lane_wait")

    assert lanes.reconcile_lanes() == [1]
    assert _slot(session, 1).is_available


# ---- idle-after-finish: clock starts at finished_at ---------------------
# AC3 / second prevention test. Do not reclaim on the next sweep (orch_749069).


def test_idle_after_finish_does_not_free_the_slot_on_the_next_sweep(session, workspace):
    """Between-stage window: a just-finished child still holds the lease."""
    lanes = _lanes(session)
    _idle_after_finish(
        session,
        workspace,
        code="T-between",
        finished_ago=timedelta(seconds=1),
        orch_code="orch_between",
    )

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).is_available is False


def test_idle_after_finish_expires_from_finished_at(session, workspace):
    """Prevention: a later last_seen_at that is not a live keep-alive does not restart."""
    lanes = _lanes(session)
    _ticket_row, orch, slot = _idle_after_finish(
        session,
        workspace,
        code="T-idle",
        finished_ago=EXPIRED,
        last_seen_ago=timedelta(seconds=1),
        orch_code="orch_idle",
    )

    assert orch.status is OrchestrationRunStatus.RUNNING
    assert lanes.slots.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available


def test_idle_after_finish_on_a_queued_orchestration_expires_from_finished_at(session, workspace):
    """QUEUED is a LIVE status; idle-after-finish is not proved alive by it."""
    lanes = _lanes(session)
    _ticket_row, orch, slot = _idle_after_finish(
        session,
        workspace,
        code="T-idle-queued",
        finished_ago=EXPIRED,
        last_seen_ago=timedelta(seconds=1),
        orch_code="orch_idle_queued",
        orch_status=OrchestrationRunStatus.QUEUED,
    )

    assert orch.status is OrchestrationRunStatus.QUEUED
    assert lanes.slots.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available


def test_idle_after_finish_on_agentless_done_expires_from_finished_at(session, workspace):
    """Cursor on terminal agentless done is idle-after-finish, not person-wait."""
    lanes = _lanes(session)
    _idle_after_finish(
        session,
        workspace,
        code="T-done",
        stage_key="done",
        stage_status=StageStatus.DONE,
        finished_ago=EXPIRED,
        last_seen_ago=timedelta(seconds=1),
        orch_code="orch_done_idle",
    )

    assert lanes.slots.reconcile_slots() == [1]


def test_idle_after_finish_on_agentless_done_keeps_the_slot_inside_the_lease(session, workspace):
    """Do not next-sweep agentless done: 3536 owns landing continuation."""
    lanes = _lanes(session)
    _idle_after_finish(
        session,
        workspace,
        code="T-done-fresh",
        stage_key="done",
        stage_status=StageStatus.DONE,
        finished_ago=timedelta(seconds=2),
        orch_code="orch_done_fresh",
    )

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).is_available is False


def test_settle_expired_leases_uses_the_idle_after_finish_clock(session, workspace):
    """Occupancy and leftover-run settle share one clock, or resume stays blocked."""
    _lanes(session)
    _ticket_row, orch, _slot_row = _idle_after_finish(
        session,
        workspace,
        code="T-settle",
        finished_ago=EXPIRED,
        last_seen_ago=timedelta(seconds=1),
        orch_code="orch_settle",
    )

    settled = settle_expired_orchestration_leases(session)

    assert orch.id in {run.id for run in settled}
    session.refresh(orch)
    assert orch.status is OrchestrationRunStatus.FAILED


def test_a_live_keep_alive_holds_idle_after_finish_past_finished_at(session, workspace):
    """A land-verification keep-alive still renewing last_seen_at keeps the slot."""
    lanes = _lanes(session)
    _ticket_row, orch, slot = _idle_after_finish(
        session,
        workspace,
        code="T-keepalive",
        finished_ago=EXPIRED,
        last_seen_ago=EXPIRED,
        orch_code="orch_keepalive",
    )
    bind = session.get_bind()

    with OrchestrationLeaseKeepAlive(lambda: Session(bind), orch.id, interval=60):
        session.expire_all()
        session.refresh(slot)
        assert lanes.slots.reconcile_slots() == []
        session.refresh(slot)
        assert slot.is_available is False
        session.refresh(orch)
        assert orch.status is OrchestrationRunStatus.RUNNING


def test_a_stopped_keep_alive_does_not_restart_the_idle_after_finish_clock(session, workspace):
    """Mutation: any recent last_seen_at keeps the slot, even after the keep-alive exits."""
    lanes = _lanes(session)
    _ticket_row, orch, slot = _idle_after_finish(
        session,
        workspace,
        code="T-keepalive-stopped",
        finished_ago=EXPIRED,
        last_seen_ago=EXPIRED,
        orch_code="orch_keepalive_stopped",
    )
    bind = session.get_bind()
    with OrchestrationLeaseKeepAlive(lambda: Session(bind), orch.id, interval=60):
        session.expire_all()

    session.refresh(slot)
    assert lanes.slots.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available


def _nested_idle_parent(
    session: Session,
    workspace: Workspace,
    *,
    code: str,
    depth: int = 1,
) -> tuple[OrchestrationRun, OrchestrationRun, AgentSlot]:
    """Parent occupies the slot; the deepest descendant finished past the lease."""
    parent = _ticket(session, workspace.id, f"{code}-p")
    now = datetime.now(timezone.utc)
    parent_orch = _orch(
        session,
        parent,
        f"orch_{code}_p",
        status=OrchestrationRunStatus.RUNNING,
        started_at=now - EXPIRED - timedelta(minutes=1),
        last_seen_at=now - EXPIRED,
    )
    node = parent
    descendant_orch = parent_orch
    for index in range(depth):
        child = _ticket(session, workspace.id, f"{code}-d{index}")
        child.parent_ticket_id = node.id
        session.add(child)
        session.commit()
        descendant_orch = _orch(
            session,
            child,
            f"orch_{code}_d{index}",
            status=OrchestrationRunStatus.RUNNING,
            started_at=now - EXPIRED - timedelta(minutes=1),
            last_seen_at=now - EXPIRED,
        )
        node = child
    _finished_child(
        session,
        node,
        descendant_orch,
        run_code=f"run_{code}",
        finished_ago=EXPIRED,
    )
    slot = _occupy(session, 1, current_orchestration_run_id=parent_orch.id)
    session.refresh(parent_orch)
    assert parent_orch.status is OrchestrationRunStatus.RUNNING
    return parent_orch, descendant_orch, slot


def test_a_descendant_keep_alive_holds_the_parent_slot_past_finished_at(session, workspace):
    """A nested land-verification keep-alive shares the ancestor slot."""
    lanes = _lanes(session)
    parent_orch, child_orch, slot = _nested_idle_parent(session, workspace, code="T-desc-ka")
    bind = session.get_bind()

    with OrchestrationLeaseKeepAlive(lambda: Session(bind), child_orch.id, interval=60):
        session.expire_all()
        assert lanes.slots.reconcile_slots() == []
        session.refresh(slot)
        assert slot.is_available is False
        settled = settle_expired_orchestration_leases(session)
        assert parent_orch.id not in {run.id for run in settled}
        session.refresh(parent_orch)
        assert parent_orch.status is OrchestrationRunStatus.RUNNING

    session.refresh(slot)
    assert lanes.slots.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available


def test_a_descendant_gate_capacity_hold_holds_the_parent_slot_past_finished_at(session, workspace):
    """A nested gate-capacity wait holds the child id; the parent still occupies."""
    lanes = _lanes(session)
    parent_orch, child_orch, slot = _nested_idle_parent(session, workspace, code="T-desc-gate")

    with holding_orchestration_lease(child_orch.id):
        session.expire_all()
        assert lanes.slots.reconcile_slots() == []
        session.refresh(slot)
        assert slot.is_available is False
        settled = settle_expired_orchestration_leases(session)
        assert parent_orch.id not in {run.id for run in settled}
        session.refresh(parent_orch)
        assert parent_orch.status is OrchestrationRunStatus.RUNNING

    session.refresh(slot)
    session.refresh(parent_orch)
    parent_orch.last_seen_at = datetime.now(timezone.utc)
    session.add(parent_orch)
    session.commit()
    assert lanes.slots.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available


def test_a_grandchild_keep_alive_holds_the_root_slot_past_finished_at(session, workspace):
    """The hold may sit two levels down; nested children occupy no slot of their own."""
    lanes = _lanes(session)
    parent_orch, grand_orch, slot = _nested_idle_parent(
        session, workspace, code="T-grand-ka", depth=2
    )
    bind = session.get_bind()

    with OrchestrationLeaseKeepAlive(lambda: Session(bind), grand_orch.id, interval=60):
        session.expire_all()
        assert lanes.slots.reconcile_slots() == []
        session.refresh(slot)
        assert slot.current_orchestration_run_id == parent_orch.id

    session.refresh(slot)
    assert lanes.slots.reconcile_slots() == [1]


def test_await_child_run_holds_the_occupying_slot_past_finished_at(session, workspace):
    """The parent stamp from await_child_run is ignored after a descendant finish."""
    lanes = _lanes(session)
    parent_orch, child_orch, slot = _nested_idle_parent(session, workspace, code="T-await")
    running = OrchestrationAlreadyRunning(child_orch)

    def finish_the_child(_seconds: float) -> None:
        session.expire_all()
        assert lanes.slots.reconcile_slots() == []
        session.refresh(slot)
        assert slot.is_available is False
        session.refresh(parent_orch)
        assert parent_orch.status is OrchestrationRunStatus.RUNNING
        session.refresh(child_orch)
        child_orch.status = OrchestrationRunStatus.SUCCEEDED
        session.add(child_orch)
        session.commit()

    with patch("loregarden.services.child_run_wait.time.sleep", finish_the_child):
        await_child_run(session, parent_orch, running, poll_seconds=0)

    session.refresh(parent_orch)
    parent_orch.last_seen_at = datetime.now(timezone.utc)
    session.add(parent_orch)
    session.commit()
    assert lanes.slots.reconcile_slots() == [1]
    session.refresh(slot)
    assert slot.is_available


def test_a_queued_orchestration_that_has_not_dispatched_keeps_its_slot(session, workspace):
    """Mutation: clocking idle-after-finish on the ticket's last agent, not this run.

    Live slots 5 and 6 on 2027-01-01 held QUEUED orchs whose ticket's previous
    agents had finished hours earlier; this orchestration had not dispatched.
    """
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-queued-fresh")
    previous = _orch(
        session,
        ticket,
        "orch_previous_attempt",
        status=OrchestrationRunStatus.SUCCEEDED,
    )
    _finished_child(
        session,
        ticket,
        previous,
        run_code="run_previous_attempt",
        finished_ago=EXPIRED,
    )
    now = datetime.now(timezone.utc)
    orch = _orch(
        session,
        ticket,
        "orch_queued_fresh",
        status=OrchestrationRunStatus.QUEUED,
        created_at=now,
        started_at=now,
        last_seen_at=now,
    )
    _occupy(session, 1, current_orchestration_run_id=orch.id)

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).current_orchestration_run_id == orch.id


def test_an_external_harness_keeps_its_slot_on_a_recent_last_seen(session, workspace):
    """3507: the last_seen_at-only external occupancy arm stays."""
    lanes = _lanes(session)
    ticket = _ticket(session, workspace.id, "T-ext")
    now = datetime.now(timezone.utc)
    orch = _orch(
        session,
        ticket,
        "orch_ext",
        status=OrchestrationRunStatus.RUNNING,
        external_harness=ExternalHarness.CODEX,
        started_at=now - EXPIRED,
        last_seen_at=now - timedelta(minutes=1),
    )
    _finished_child(
        session,
        ticket,
        orch,
        run_code="run_ext",
        finished_ago=EXPIRED,
    )
    _occupy(session, 1, current_orchestration_run_id=orch.id)

    assert lanes.slots.reconcile_slots() == []
    assert _slot(session, 1).is_available is False


# ---- re-entry invariant -------------------------------------------------


def _dead_occupant_invariant():
    matches = [item for item in INVARIANTS if item.name == DEAD_OCCUPANT_INVARIANT]
    assert matches, f"{DEAD_OCCUPANT_INVARIANT} is not registered"
    return matches[0]


def test_dead_orchestration_occupants_invariant_is_expected_and_runs_before_lanes():
    invariant = _dead_occupant_invariant()
    assert invariant.reentry is InvariantReentry.EXPECTED
    assert invariant.ticket == "lg-carry-product-3515"
    assert (
        invariant.prevented_by == "server/tests/test_queue_slot_occupancy.py"
        "::test_person_wait_with_terminal_agents_does_not_hold_a_live_slot"
    )
    scheduled = [step.name for step in PERIODIC_STEPS]
    assert scheduled.index(DEAD_OCCUPANT_INVARIANT) < scheduled.index("reconcile_lanes")


def test_dead_occupant_detector_names_a_person_wait_slot(session, workspace):
    _lanes(session)
    _ticket_row, _orch, slot = _person_wait(
        session, workspace, code="T-detect", orch_code="orch_detect"
    )
    invariant = _dead_occupant_invariant()

    violations = invariant.detect(session)

    assert slot.id in {row.subject_id for row in violations}


def test_dead_occupant_detector_names_an_idle_after_finish_slot(session, workspace):
    """Mutation: detector keyed on AWAITING misses idle-after-finish, including done."""
    _lanes(session)
    _ticket_row, _orch, slot = _idle_after_finish(
        session,
        workspace,
        code="T-detect-idle",
        finished_ago=EXPIRED,
        last_seen_ago=timedelta(seconds=1),
        orch_code="orch_detect_idle",
    )
    invariant = _dead_occupant_invariant()

    violations = invariant.detect(session)

    assert slot.id in {row.subject_id for row in violations}


def test_dead_occupant_detector_spares_a_live_keep_alive(session, workspace):
    """Mutation: detector keyed on finished_at alone names a keep-alive wait."""
    _lanes(session)
    _ticket_row, orch, slot = _idle_after_finish(
        session,
        workspace,
        code="T-detect-keepalive",
        finished_ago=EXPIRED,
        last_seen_ago=EXPIRED,
        orch_code="orch_detect_keepalive",
    )
    bind = session.get_bind()
    invariant = _dead_occupant_invariant()

    with OrchestrationLeaseKeepAlive(lambda: Session(bind), orch.id, interval=60):
        session.expire_all()
        violations = invariant.detect(session)

    assert slot.id not in {row.subject_id for row in violations}


def test_dead_occupant_detector_spares_a_descendant_keep_alive(session, workspace):
    """Mutation: detector keyed on the occupant id names a nested keep-alive."""
    _lanes(session)
    _parent_orch, child_orch, slot = _nested_idle_parent(
        session, workspace, code="T-detect-desc-ka"
    )
    bind = session.get_bind()
    invariant = _dead_occupant_invariant()

    with OrchestrationLeaseKeepAlive(lambda: Session(bind), child_orch.id, interval=60):
        session.expire_all()
        violations = invariant.detect(session)

    assert slot.id not in {row.subject_id for row in violations}


def test_dead_occupant_repair_closes_the_leftover_person_wait_run(session, workspace):
    _lanes(session)
    ticket, orch, slot = _person_wait(session, workspace, code="T-repair", orch_code="orch_repair")
    invariant = _dead_occupant_invariant()
    violations = invariant.detect(session)

    assert invariant.repair is not None
    invariant.repair(session, violations)

    session.refresh(slot)
    session.refresh(orch)
    assert slot.is_available
    assert orch.status is OrchestrationRunStatus.SUCCEEDED
    assert find_active_orchestration_run(session, ticket.id) is None
