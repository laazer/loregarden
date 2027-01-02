"""Re-entry is caught: a lane held through a capacity wait — AC9.

The third of a bad state's four jobs (`docs/fixing-a-bad-state.md`). Prevention
is the yield itself plus AC2's census; this is the guard against a writer that
skips it — a process where no yielder was installed, a path added after the
census, a re-claim that never completed.

The grace period is load-bearing and is the whole difficulty of the detector. A
legitimate re-claim window looks exactly like the defect: the run holds a lane
and has a waiting lease. Without the grace the invariant fires on every
legitimate wait and the repair releases lanes out from under live runs — a fix
strictly worse than the state it repairs, which is the shape the inherited
learning about releasing a lease whose process still runs already paid for. So
the condition is "continuously for longer than one re-claim budget", and the
budget is `settings.gate_capacity_wait_seconds`, reused rather than added to.

`_dead_orchestration_occupants`, `_occupant_is_live`, `orchestration_holds_slot`
and `orchestration_lease_expired` are NOT touched and nothing here re-specifies
them (AC8): this invariant is upstream of that predicate, which is what keeps
lg-carry-product-3507's shapes true by construction.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from loregarden.config import settings
from loregarden.models.domain import (
    AgentSlot,
    CapacityPool,
    DockerFootprint,
    DockerHolderKind,
    DockerLease,
    DockerLeaseStatus,
    InvariantReentry,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    TicketState,
)
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.lane_count import store_lane_count
from loregarden.services.parallel_queue import ParallelQueueService
from sqlmodel import Session, select
from tests.capacity_ceiling import pin_docker_ceiling
from tests.factories import make_agent_run, make_ticket, make_workspace

LANES = 6

#: The name the registry and `reconciliation.PERIODIC_STEPS` both carry. Looked
#: up by name rather than imported from a module, so the implementer may put the
#: detector where the import graph allows — `services.invariants` reaches
#: `OrchestrationService`, and the sibling learning records two families of
#: cycles hit exactly that way.
INVARIANT_NAME = "capacity_waiters_hold_no_lane"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="ceiling", autouse=True)
def ceiling_fixture(session):
    return pin_docker_ceiling(session)


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    return make_workspace(session, slug="capacity-reentry")


@pytest.fixture(name="lanes", autouse=True)
def lanes_fixture(session):
    store_lane_count(session, LANES)
    ParallelQueueService(session, max_concurrent=LANES).initialize_slots()
    return LANES


@pytest.fixture(name="invariant")
def invariant_fixture():
    found = [inv for inv in INVARIANTS if inv.name == INVARIANT_NAME]
    assert found, (
        f"{INVARIANT_NAME} is not in invariant_registry.INVARIANTS; AC9 asks for it in "
        "both INVARIANTS and reconciliation.PERIODIC_STEPS"
    )
    return found[0]


def _holding_lane(
    session: Session,
    workspace,
    *,
    slot: int,
    yielded_slot: int | None = None,
) -> OrchestrationRun:
    ticket = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
        last_seen_at=datetime.now(timezone.utc),
        yielded_slot_number=yielded_slot,
    )
    session.add(orch_run)
    session.commit()
    row = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot)).one()
    row.is_available = False
    row.current_orchestration_run_id = orch_run.id
    row.assigned_at = datetime.now(timezone.utc)
    session.add(row)
    session.commit()
    return orch_run


def _waiting_for(session: Session, orch_run: OrchestrationRun, *, seconds: float) -> DockerLease:
    """A lease this run has been queued on for `seconds`."""
    now = datetime.now(timezone.utc)
    lease = DockerLease(
        status=DockerLeaseStatus.WAITING,
        holder_kind=DockerHolderKind.ORCHESTRATION,
        holder_label=f"run {orch_run.run_code} · loregarden · lg-carry-product-3560",
        orchestration_run_id=orch_run.id,
        footprint=DockerFootprint.CUSTOM,
        cpus=0.5,
        memory_mb=512,
        pool=CapacityPool.HOST,
        requested_at=now - timedelta(seconds=seconds),
        last_polled_at=now - timedelta(seconds=30),
    )
    session.add(lease)
    session.commit()
    return lease


def _budget() -> float:
    return settings.gate_capacity_wait_seconds


def _slot_of(session: Session, orch_run: OrchestrationRun) -> AgentSlot | None:
    session.expire_all()
    return session.exec(
        select(AgentSlot).where(AgentSlot.current_orchestration_run_id == orch_run.id)
    ).first()


# ---- the registration ------------------------------------------------------


def test_it_is_registered_as_a_defect_with_the_test_that_prevents_it(invariant) -> None:
    """DEFECT, not EXPECTED: a lane held through a capacity wait means a writer
    skipped the yield, which AC2's census is what prevents."""
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant.prevented_by, "a DEFECT invariant must name the test that guards the writers"
    assert invariant.repair is not None, "AC9 asks it to repair by releasing the lane"


# ---- what it names ---------------------------------------------------------


def test_a_lane_held_past_the_re_claim_budget_is_named(session, workspace, invariant) -> None:
    """The state itself: busy lane, WAITING lease, no `yielded_slot_number`, and
    it has been that way for longer than one re-claim budget."""
    orch_run = _holding_lane(session, workspace, slot=3)
    _waiting_for(session, orch_run, seconds=_budget() * 2)

    violations = invariant.detect(session)

    assert [v.ticket_id for v in violations] == [orch_run.ticket_id]
    assert "3" in violations[0].detail, violations[0].detail


def test_a_lane_inside_its_re_claim_window_is_not_named(session, workspace, invariant) -> None:
    """The grace, and the reason the detector is hard.

    A run one second into a legitimate wait has the identical row shape. Naming
    it would make the repair release a lane from under a live run on every
    reconcile pass.
    """
    orch_run = _holding_lane(session, workspace, slot=3)
    _waiting_for(session, orch_run, seconds=_budget() / 2)

    assert invariant.detect(session) == []


def test_a_lane_exactly_at_the_budget_is_not_named(session, workspace, invariant) -> None:
    """The boundary, spelled out: "longer than", so the budget itself is still
    inside the window. A `>=` here fires on a wait that is still legitimate."""
    orch_run = _holding_lane(session, workspace, slot=2)
    _waiting_for(session, orch_run, seconds=_budget())

    assert invariant.detect(session) == []


def test_a_healthy_mid_stage_run_is_not_named(session, workspace, invariant) -> None:
    """AC9's second negative, and AC8's shape: a run working inside a stage holds
    its lane legitimately and must never be reaped. It has no waiting lease at
    all, which is the whole difference."""
    orch_run = _holding_lane(session, workspace, slot=4)
    run = make_agent_run(
        session,
        workspace_id=workspace.id,
        ticket_id=orch_run.ticket_id,
        stage_key="implement",
    )
    run.orchestration_run_id = orch_run.id
    run.status = RunStatus.RUNNING
    session.add(run)
    session.commit()

    assert invariant.detect(session) == []
    assert _slot_of(session, orch_run) is not None


def test_a_run_that_did_yield_is_not_named(session, workspace, invariant) -> None:
    """`yielded_slot_number` set is the run doing exactly what the fix asks. The
    detector keys on its ABSENCE; keyed on the lease alone it would name every
    correctly yielded run, and the repair would release a lane nobody holds."""
    orch_run = _holding_lane(session, workspace, slot=5, yielded_slot=5)
    _waiting_for(session, orch_run, seconds=_budget() * 2)

    assert invariant.detect(session) == []


def test_a_granted_lease_is_not_a_wait(session, workspace, invariant) -> None:
    """A run holding its lease and working is the normal state of every lane on
    the board. Only `waiting` counts — the stored lowercase value."""
    orch_run = _holding_lane(session, workspace, slot=1)
    lease = _waiting_for(session, orch_run, seconds=_budget() * 2)
    lease.status = DockerLeaseStatus.HELD
    lease.granted_at = datetime.now(timezone.utc)
    session.add(lease)
    session.commit()

    assert invariant.detect(session) == []


def test_a_waiter_with_no_lane_is_not_this_invariants_business(
    session, workspace, invariant
) -> None:
    """The post-fix steady state: a capacity waiter holding no lane is correct,
    and the board's `waiting_for_capacity` list is where it belongs."""
    ticket = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
        last_seen_at=datetime.now(timezone.utc),
    )
    session.add(orch_run)
    session.commit()
    _waiting_for(session, orch_run, seconds=_budget() * 2)

    assert invariant.detect(session) == []


# ---- what it does ----------------------------------------------------------


def test_the_repair_releases_the_lane_and_leaves_the_wait_alone(
    session, workspace, invariant
) -> None:
    """Releasing the LANE, not the capacity lease.

    The run is alive and still in line; taking its place in line away would
    convert a double-booked lane into a lost wait. The lane is the resource that
    should not be held, so the lane is what comes back.
    """
    orch_run = _holding_lane(session, workspace, slot=6)
    lease = _waiting_for(session, orch_run, seconds=_budget() * 2)
    violations = invariant.detect(session)

    repaired = invariant.repair(session, violations)

    assert repaired == 1
    session.expire_all()
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 6)).one()
    assert slot.is_available
    assert slot.current_orchestration_run_id is None
    assert session.get(DockerLease, lease.id).status is DockerLeaseStatus.WAITING


def test_the_repair_re_checks_before_it_releases(session, workspace, invariant) -> None:
    """Repair runs on violations read earlier, and the world moves between the
    two: a run whose re-claim completed in between must not lose its lane to a
    stale reading."""
    orch_run = _holding_lane(session, workspace, slot=2)
    lease = _waiting_for(session, orch_run, seconds=_budget() * 2)
    violations = invariant.detect(session)
    assert violations

    lease.status = DockerLeaseStatus.HELD
    lease.granted_at = datetime.now(timezone.utc)
    session.add(lease)
    session.commit()

    assert invariant.repair(session, violations) == 0
    assert _slot_of(session, orch_run) is not None


def test_a_clean_pool_is_silent(session, invariant) -> None:
    """Over the live database on 2027-01-01 this returned 0: `status='waiting'`
    with an orchestration run returned 0 rows and `agent_slots` held 0 busy
    lanes. A detector validated only against that has examined nothing, which is
    what every test above is for — but the quiet case must still be quiet."""
    assert invariant.detect(session) == []


def test_an_agent_run_lease_holds_the_lane_the_same_way(session, workspace, invariant) -> None:
    """C2 and C3 stamp `holder_kind` AGENT_RUN, not ORCHESTRATION. A detector
    keyed on the holder kind rather than on `orchestration_run_id` would see the
    parent-lease arm and miss both of those."""
    orch_run = _holding_lane(session, workspace, slot=4)
    lease = _waiting_for(session, orch_run, seconds=_budget() * 2)
    lease.holder_kind = DockerHolderKind.AGENT_RUN
    lease.pool = CapacityPool.DOCKER
    session.add(lease)
    session.commit()

    assert [v.ticket_id for v in invariant.detect(session)] == [orch_run.ticket_id]
