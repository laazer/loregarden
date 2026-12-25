"""Settling the run is not freeing the lane (3507 AC4).

Measured on 2026-12-24: a person settled the stranded AgentRun by hand at
15:10:13, and the execution slot stayed held until 15:36:25 — a further 26
minutes, with four tickets queued behind it. Nothing was broken in the hand
settlement. `agent_slots` binds `current_orchestration_run_id`, not the agent
run, and `run_concurrency._latest_activity` credits the latest child's
`finished_at` to its parent — so the act of settling the child re-armed the
30-minute orchestration lease the sweep was trying to let expire. Any sweep that
only settles the AgentRun leaves the lane held for a full ORCHESTRATION_LEASE
*after* it acts.

That child-finish credit is correct for the driver it was written for: a builtin
orchestration dispatches the next stage within seconds of a child exiting, and
`orch_749069` died 345ms into that window with every stage green. The credit
stops applying only to an external-harness orchestration, where the just-settled
child is the harness that stopped reporting and there is no next dispatch coming.

So this file asserts the whole path in ONE pass of `reconcile_once`. One, not
two: a two-pass assertion is satisfied by exactly the implementation that cost
26 minutes, and `PERIODIC_STEPS` already orders agent runs → orchestration
leases → lanes for it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from loregarden.models.domain import (
    AgentSlot,
    OrchestrationRunStatus,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
)
from loregarden.services.reconciliation import reconcile_once
from loregarden.services.runs.run_concurrency import (
    ORCHESTRATION_LEASE,
    orchestration_lease_expired,
)
from loregarden.services.runs.run_lease import EXTERNAL_HARNESS_LEASE
from loregarden.services.runs.run_service import settle_expired_agent_runs
from sqlmodel import Session, select
from tests.external_lease_fixtures import (  # noqa: F401 - fixtures reach pytest by name
    check_out,
    go_quiet,
    quiet_orchestration,
    single_ticket_fixture,
    stage_status,
)

#: How long ago the harness checked the stage out and went silent. Past the
#: two-hour run lease and past the 30-minute orchestration lease, which is the
#: situation a lapse always is: the orchestration's only renewal was the
#: checkout itself.
SINCE_CHECKOUT = EXTERNAL_HARNESS_LEASE + timedelta(minutes=30)


def _bind_lane(session: Session, slot_number: int, orch_run_id: str) -> AgentSlot:
    """Bind an existing lane to this orchestration, the way admission binds it.

    The seeded workspace already has its six lanes, so this updates one rather
    than inserting a seventh: a slot number is unique, and a test that invented
    a lane would not be testing the pool the queue reads.
    """
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot_number)).one()
    slot.is_available = False
    slot.current_run_id = None
    slot.current_orchestration_run_id = orch_run_id
    slot.released_at = None
    session.add(slot)
    session.commit()
    session.refresh(slot)
    return slot


@pytest.fixture(name="stranded")
def stranded_fixture(db_session: Session, single_ticket: Ticket):
    """A checked-out external stage holding a lane, silent since the checkout.

    The slot is bound the way `QueueAdmissionService` binds it — by
    orchestration, which is the detail the hand settlement ran into.
    """
    orch_run, runs = check_out(db_session, single_ticket)
    run = go_quiet(db_session, runs[0], ago=SINCE_CHECKOUT)
    quiet_orchestration(db_session, orch_run, ago=SINCE_CHECKOUT)
    slot = _bind_lane(db_session, 1, orch_run.id)
    return single_ticket, orch_run, run, slot


def test_one_reconciliation_pass_frees_the_lane(db_session: Session, stranded):
    """AC4, all three readings after exactly one pass."""
    ticket, orch_run, run, slot = stranded

    failures = reconcile_once(db_session)

    assert failures == [], f"reconciliation steps raised: {failures}"
    db_session.refresh(run)
    db_session.refresh(ticket)
    db_session.refresh(slot)
    assert run.status == RunStatus.FAILED, f"the lapsed run reads {run.status.value}"
    assert stage_status(db_session, ticket, run.stage_key) == StageStatus.PENDING, (
        "the stage did not come back to pending, so nothing can pick the work up"
    )
    assert slot.is_available is True, (
        "the run was settled and the lane is still held — the measured 26-minute "
        "residual hold, which is what AC4's one-pass assertion exists to catch"
    )
    assert slot.current_orchestration_run_id is None


def test_the_sweep_does_not_rearm_the_lease_it_is_letting_expire(db_session: Session, stranded):
    """RA5/RA6 at the row, so the failure is diagnosable when the pass above fails.

    Two ways to re-arm it, and the one-pass test cannot tell them apart: the
    settlement core calling `touch_lease` (which the `renew_lease=False` flag is
    for), or `_latest_activity` crediting the child's `finished_at`. This asserts
    the stamp is untouched and the predicate agrees; a failure here names the
    first, a pass here with the one above failing names the second.
    """
    _, orch_run, run, _ = stranded
    before = orch_run.last_seen_at

    settle_expired_agent_runs(db_session)

    db_session.refresh(orch_run)
    assert orch_run.last_seen_at == before, (
        "the sweep renewed the orchestration lease on behalf of the harness it had just judged dead"
    )
    assert orchestration_lease_expired(db_session, orch_run) is True, (
        "with its only child settled and its lease stamp two hours old, the orchestration "
        "still reads alive; something credited the settle as activity"
    )


def test_a_builtin_orchestration_still_counts_a_just_finished_child(
    db_session: Session, single_ticket: Ticket
):
    """The discriminator, and the regression this change can cause.

    `orch_749069` was reaped 345ms after its last reviewer passed, with every
    stage green, because the in-flight veto lapses the instant a stage's last
    agent exits and the next dispatch takes seconds. Removing the child-finish
    credit outright — rather than only for an external-harness orchestration —
    brings that back, and every test in this file passes while it does.
    """
    from tests.factories import make_agent_run, make_orchestration_run

    orch = make_orchestration_run(
        db_session,
        workspace_id=single_ticket.workspace_id,
        ticket_id=single_ticket.id,
        run_code="orch_builtin",
    )
    assert orch.external_harness is None
    quiet_orchestration(db_session, orch, ago=ORCHESTRATION_LEASE + timedelta(minutes=15))
    child = make_agent_run(
        db_session,
        workspace_id=single_ticket.workspace_id,
        ticket_id=single_ticket.id,
        run_code="run_justdone",
        orchestration_run_id=orch.id,
        stage_key="plan",
        skill_name="",
        status="succeeded",
        command="",
        stdout="",
        stderr="",
    )
    child.finished_at = child.finished_at or datetime.now(timezone.utc)
    db_session.add(child)
    db_session.commit()

    assert orchestration_lease_expired(db_session, orch) is False, (
        "a builtin orchestration whose child finished seconds ago was judged dead; the "
        "handoff window between two stages is unprotected again"
    )


def test_a_harness_that_renewed_keeps_its_lane_through_the_pass(
    db_session: Session, single_ticket: Ticket
):
    """The other discriminator. The pass must free a lapsed lane, not every lane.

    A whole reconciliation pass is a blunt instrument to assert with, and
    "the lane came back" is satisfied by a sweep that reclaims lanes from
    harnesses that are working — which is 625 one level up, at the cost of a
    live operator's session.
    """
    orch_run, runs = check_out(db_session, single_ticket)
    slot = _bind_lane(db_session, 2, orch_run.id)

    failures = reconcile_once(db_session)

    assert failures == [], f"reconciliation steps raised: {failures}"
    db_session.refresh(runs[0])
    db_session.refresh(slot)
    assert runs[0].status == RunStatus.RUNNING
    assert slot.is_available is False, "a lane was taken from a harness inside its lease"


@pytest.mark.slow(
    reason=(
        "its `stranded` fixture checks a stage out to a harness (a real git worktree and one "
        "rendered stage prompt) and the body then runs a FULL reconciliation pass — every "
        "PERIODIC_STEP, which is the point of the suite: AC4 is an assertion about one pass, "
        "so a cheaper test would be a different test. Measured 1.4s of call plus 0.8s of "
        "fixture against a 2s budget with no load factor, 2.2s under load"
    )
)
def test_the_freed_lane_carries_no_reclaim_marker(db_session: Session, stranded):
    """AC7's last clause. The idle card is the existing one, with nothing added.

    A ghost-lane reclaim records an artifact for a person to look at, because a
    lane busy with nothing in it is a defect. This reclaim is not one — the lane
    had a real occupant and the sweep ended it — so the row must come back clean
    rather than carrying a marker that puts it in front of someone.
    """
    from tests.history_helpers import decision_kinds

    ticket, orch_run, _, slot = stranded

    reconcile_once(db_session)

    db_session.refresh(slot)
    db_session.refresh(orch_run)
    assert slot.current_run_id is None
    assert slot.released_at is not None
    assert orch_run.status != OrchestrationRunStatus.RUNNING, (
        "the lane was freed while its orchestration still reads running, so the next "
        "status read can re-bind it"
    )
    assert OrchestratorDecision.RECLAIMED_GHOST_LANE.value not in decision_kinds(
        db_session, ticket.id
    ), (
        "the reap filed a ghost-lane reclaim; this lane had a real occupant the sweep "
        "ended, so there is nothing for a person to look at"
    )
