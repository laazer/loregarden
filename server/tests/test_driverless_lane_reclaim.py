"""The repair: the lane comes back, and the unlanded work is continued, not closed.

lg-carry-product-3536, criteria 2 and 3. Reporting a driverless orchestration is
half of it; the two things that must then happen are that `reconcile_slots` gives
its execution lane back where a person can see it happened, and that the ticket
is *continued* — its terminal stage still owes a landing — rather than closed
over work nothing landed.

The rows are `tests/driverless_fixtures.py`, read from the live database; the
predicate they turn on is pinned by `test_driver_presence.py`.

What this suite asserts about the decision record: `reconcile_slots` files an
`OrchestratorDecision` of kind `reclaimed_driverless_lane` against the ticket.
A log line was priced and rejected — the 775 precedent (`RECLAIMED_GHOST_LANE`)
settled that a lane taken back from nothing is something a person must see, and
a lane taken back from a run that still read RUNNING is strictly more
surprising. The client needs no change: an unknown decision kind renders
generically and is toned as trouble, which is the right tone here.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from unittest import mock

import pytest
from loregarden.core.driver_presence import driver_host, driving
from loregarden.core.process_boot import booted_at
from loregarden.models.domain import (
    AgentSlot,
    OrchestrationRunStatus,
    QueuedRun,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.orphaned_orchestrations import (
    ORCHESTRATIONS_OUTLIVE_NO_DRIVER,
    ORPHAN_CONTINUE_MESSAGE,
)
from loregarden.services.parallel_queue import ParallelQueueService
from loregarden.services.queue_lanes import QueueLaneService
from sqlmodel import Session, select
from tests import driverless_fixtures as shapes
from tests.history_helpers import decision_kinds, decision_payloads
from tests.test_auto_mode_subtree import _make_ticket, _make_workspace

#: The decision kind this change adds. Asserted as the string a person's history
#: rail carries, so the test reads what is rendered rather than what is imported;
#: `test_the_decision_kind_is_a_member_of_the_closed_vocabulary` pins the enum.
RECLAIMED_DRIVERLESS_LANE = "reclaimed_driverless_lane"


@pytest.fixture(name="no_boot", autouse=True)
def no_boot_fixture() -> Iterator[None]:
    """No restart anywhere in this process's history, as in every test process."""
    assert booted_at() is None, "this process marked a boot; the suite's premise is gone"
    # This process would host the drivers, so its registry answers for them
    # (`core.driver_presence`). A role, not a boot time: the assertion above
    # still holds. `test_a_lane_is_not_reclaimed_by_a_process_that_hosts_no_drivers`
    # turns it off again, which is the only way to show the role decided.
    with (
        driver_host(),
        mock.patch("loregarden.services.runs.run_service.schedule_orchestration"),
    ):
        yield


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, tmp_path) -> Workspace:
    QueueLaneService(db_session, max_concurrent=6).slots.initialize_slots()
    return _make_workspace(db_session, tmp_path, "driverless-lane")


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    return _make_ticket(db_session, workspace, external_id="dl-1", title="Carry the product")


@pytest.fixture(name="pinned")
def pinned_fixture(db_session: Session, ticket: Ticket) -> shapes.DriverlessShape:
    """The observed shape with its lane pinned, as slot 4 carried it."""
    return shapes.observed_shape(db_session, ticket)


def _continuations(session: Session, ticket: Ticket) -> list[QueuedRun]:
    return list(session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).all())


# ---------------------------------------------------------------------------
# Criterion 3 — the lane comes back, and a person can see why
# ---------------------------------------------------------------------------


def test_reconcile_slots_reclaims_a_lane_from_a_driverless_running_occupant(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """Neither LIVE status nor the 30-minute lease is proof of life.

    The occupant reads RUNNING and its lease has 30 minutes to run — the run
    renewed at its last stage boundary — so both proxies say live. Only the
    absent driver says otherwise.
    """
    slot = pinned.slot
    assert slot is not None

    freed = ParallelQueueService(db_session).reconcile_slots()

    assert freed == [slot.slot_number], (
        "the lane stayed pinned to a run with no driver, so the pool is one lane short "
        "until something restarts the server"
    )
    db_session.refresh(slot)
    assert slot.is_available is True
    assert (slot.current_orchestration_run_id, slot.current_run_id) == (None, None)


def test_the_reclaim_is_recorded_against_the_ticket(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """A lane taken back from a run that still read RUNNING must be visible (775)."""
    ParallelQueueService(db_session).reconcile_slots()

    assert RECLAIMED_DRIVERLESS_LANE in decision_kinds(db_session, pinned.ticket.id), (
        "the lane was reclaimed with nothing on the history rail, so the only record that a "
        "running orchestration lost its lane is a server log line"
    )


def test_the_record_carries_the_evidence_for_its_own_sentence(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """The rows that justify the sentence: which lane, which run, when it went quiet.

    Without these the decision says a lane was reclaimed and a person cannot
    check it against the data, which is what the evidence field is for.
    """
    assert pinned.slot is not None
    ParallelQueueService(db_session).reconcile_slots()

    [payload] = [
        p
        for p in decision_payloads(db_session, pinned.ticket.id)
        if p["decision"] == RECLAIMED_DRIVERLESS_LANE
    ]

    assert payload["slot_number"] == pinned.slot.slot_number
    assert payload.get("run_code") == pinned.run.run_code
    assert payload.get("reason"), "the decision has no sentence a person can read"


def test_the_decision_kind_is_a_member_of_the_closed_vocabulary(db_session: Session):
    """`OrchestratorDecision` is deliberately closed; a kind the readers must learn."""
    from loregarden.models.domain import OrchestratorDecision

    assert OrchestratorDecision("reclaimed_driverless_lane").value == RECLAIMED_DRIVERLESS_LANE


def test_a_lane_whose_driver_is_registered_is_not_reclaimed(db_session: Session, ticket: Ticket):
    """The property the reclaim must not cost: a live run keeps its lane.

    Built from orch_ed06e0 as it read live — quiet on child finishes for five
    times DRIVER_GRACE while its driver sat inside the landing. A sweep that
    frees this lane takes it from work that is running.
    """
    shape = shapes.live_near_miss(db_session, ticket)
    assert shape.slot is not None

    with driving(shape.run.id):
        assert ParallelQueueService(db_session).reconcile_slots() == []

    db_session.refresh(shape.slot)
    assert shape.slot.is_available is False
    assert decision_kinds(db_session, ticket.id) == []


def test_a_lane_holding_nothing_is_still_a_ghost_reclaim(db_session: Session, ticket: Ticket):
    """The neighbouring condition, unchanged: both occupant ids null is not this.

    A different repair (`record_ghost_reclaim`) and a different decision kind.
    Asserted here because the new branch sits beside it in the same sweep, and
    a fix that widened the ghost path instead of adding to it would pass every
    test above.
    """
    slot = db_session.exec(select(AgentSlot).where(AgentSlot.slot_number == 2)).one()
    slot.is_available = False
    slot.current_orchestration_run_id = None
    slot.current_run_id = None
    slot.assigned_at = shapes.now() - timedelta(hours=1)
    db_session.add(slot)
    db_session.commit()

    assert ParallelQueueService(db_session).reconcile_slots() == [2]
    assert RECLAIMED_DRIVERLESS_LANE not in decision_kinds(db_session, ticket.id)


# ---------------------------------------------------------------------------
# Criterion 2 — continued on the run's own terms, not closed over unlanded work
# ---------------------------------------------------------------------------


def test_the_ticket_is_queued_to_finish_on_the_runs_own_terms(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """Not merely that the run reached a terminal status: the ticket is queued.

    The terminal stage is PENDING because the landing is still owed
    (`_terminal_stage_owes_a_landing`), so a repair that only closed the run
    would leave the work unlanded and the ticket waiting for a person — the
    state this whole ticket is about, one step further on.
    """
    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert (result.found, result.repaired) == (1, 1)
    [entry] = _continuations(db_session, pinned.ticket)
    assert entry.auto_approve is True, "the continuation must run on the old run's terms"
    assert entry.driver == pinned.run.driver.value
    db_session.refresh(pinned.run)
    assert pinned.run.status is OrchestrationRunStatus.SUCCEEDED
    assert pinned.run.error_message == ORPHAN_CONTINUE_MESSAGE


def test_the_continuation_waits_in_the_lane_the_reaped_run_held(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """Queue first, in the lane being released, or the repair hands capacity away.

    The lane this run holds is the lane the continuation waits first in; a
    continuation queued elsewhere goes behind whatever the pool admits next.
    """
    assert pinned.slot is not None
    run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    [entry] = _continuations(db_session, pinned.ticket)
    assert entry.slot_number == pinned.slot.slot_number


def test_the_continuation_is_not_reaped_by_the_next_sweep(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """The reap/continue loop: this ticket's own continuation is the row at risk."""
    run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    second = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert second.found == 0, "the sweep reaped the run it had already settled"
    assert len(_continuations(db_session, pinned.ticket)) == 1, (
        "a second continuation was queued for the same ticket, which is the loop"
    )


def test_the_orchestration_the_continuation_starts_is_not_reaped_on_sight(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """The same loop one step later, where it actually bites.

    The continuation's own run goes RUNNING a few statements before `execute`
    can register its id, and the quiet clock reads from the latest *child*
    finish — which on this ticket is 21 minutes old the instant the new run
    starts. Without the adoption-age clause the next sweep reaps the very run
    the repair queued, forever.
    """
    run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)
    adopted = shapes.make_orchestration(
        db_session,
        pinned.ticket,
        run_code="orch_continuation",
        started_ago=timedelta(seconds=3),
        renewed_ago=timedelta(seconds=3),
    )

    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert result.found == 0, (
        f"the continuation's own run ({adopted.run_code}) was reaped in its adoption window"
    )
    db_session.refresh(adopted)
    assert adopted.status is OrchestrationRunStatus.RUNNING


@pytest.mark.parametrize("state", [TicketState.DONE, TicketState.WONT_DO, TicketState.PARKED])
def test_a_ticket_closed_by_a_person_meanwhile_is_settled_without_a_continuation(
    db_session: Session, pinned: shapes.DriverlessShape, state: TicketState
):
    """The one way the repair still closes a run over a PENDING terminal stage.

    Checked rather than assumed (criterion 2's scenario). `_driver_would_stop`
    returns True for a closed or parked ticket, and `_settle` then finishes with
    no continuation — and for a terminal stage still reading PENDING that state
    is reachable exactly one way: a person closed or parked the ticket while the
    run was pinned. The workflow's own derivation cannot produce it, because the
    thing that writes DONE on a terminal stage is the landing inside
    `_finish_workflow`, which is the pass that never came. Closing the run is
    right in that case: queueing a continuation would restart work a person
    stopped. Recorded here so the next reader does not re-derive it.
    """
    pinned.ticket.state = state
    db_session.add(pinned.ticket)
    db_session.commit()

    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert (result.found, result.repaired) == (1, 1)
    assert _continuations(db_session, pinned.ticket) == []
    db_session.refresh(pinned.run)
    assert pinned.run.status is not OrchestrationRunStatus.RUNNING


def test_the_lane_passes_from_the_reaped_run_to_its_continuation(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """Risk 5 at the rows: a ticket queued into a lane still held, or a run with none.

    The repair queues first and finishes second, so lane 4 is handed straight
    from the reaped run to the continuation rather than going back to the pool —
    measured, not assumed: the continuation is promoted inside the same pass and
    binds the lane to its own claim. What must not survive is the *reaped* run
    holding it, which is the pin this ticket is about.
    """
    assert pinned.slot is not None

    run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)
    ParallelQueueService(db_session).reconcile_slots()

    db_session.expire_all()
    slot = db_session.exec(
        select(AgentSlot).where(AgentSlot.slot_number == pinned.slot.slot_number)
    ).one()
    run = db_session.get(type(pinned.run), pinned.run.id)
    assert run is not None and run.status is OrchestrationRunStatus.SUCCEEDED
    assert slot.current_orchestration_run_id != pinned.run.id, (
        "the reaped run still holds its lane after both the repair and the sweep"
    )
    [entry] = _continuations(db_session, pinned.ticket)
    assert entry.slot_number == pinned.slot.slot_number
    assert slot.is_available is False, (
        "the lane went back to the pool instead of to the continuation waiting in it, "
        "which puts this ticket behind whatever the pool admits next"
    )
    assert slot.current_orchestration_run_id == entry.orchestration_run_id


def test_a_lane_is_not_reclaimed_by_a_process_that_hosts_no_drivers(
    db_session: Session, pinned: shapes.DriverlessShape
):
    """The CLI and the stdio MCP server run this sweep, and drive nothing.

    `reconcile_slots` is reached from `QueueAdmissionService.reserve_orchestration`,
    so every `loregarden_start_orchestration` runs it — including one from
    `./scripts/loregarden-cli.sh mcp call`, which executes the tool in its own
    process against the live database, and one from the stdio MCP server under
    `LOREGARDEN_MCP_INPROCESS=1`. Their registries are empty because they never
    drove anything, not because the driver is gone. Without the role check this
    is the row they would act on: a healthy run is quiet for longer than
    DRIVER_GRACE through every landing and gate evaluation, so such a process
    would take the lane while the driver worked in the server.

    The same rows as `test_reconcile_slots_reclaims_a_lane_from_a_driverless_running_occupant`,
    with the role as the only input flipped.
    """
    assert pinned.slot is not None

    with driver_host(False):
        assert ParallelQueueService(db_session).reconcile_slots() == []

    db_session.refresh(pinned.slot)
    assert pinned.slot.is_available is False
    assert pinned.slot.current_orchestration_run_id == pinned.run.id
    assert decision_kinds(db_session, pinned.ticket.id) == [], (
        "a process that drives nothing recorded a lane reclaim against a live ticket"
    )


def test_a_lane_held_by_a_queued_claim_is_left_alone(db_session: Session, ticket: Ticket):
    """QUEUED is not this condition: its driver has not started, so none is missing.

    A predicate applied to a claim still waiting for its lane takes the lane
    away from the queue that was about to serve it, and at worst loops the claim
    against its own continuation (risk 2).
    """
    run = shapes.make_orchestration(
        db_session,
        ticket,
        run_code="orch_queued",
        status=OrchestrationRunStatus.QUEUED,
        renewed_ago=timedelta(seconds=30),
    )
    slot = shapes.pin_lane(db_session, run, slot_number=5)

    assert ParallelQueueService(db_session).reconcile_slots() == []

    db_session.refresh(slot)
    assert slot.is_available is False
    assert RECLAIMED_DRIVERLESS_LANE not in decision_kinds(db_session, ticket.id)
