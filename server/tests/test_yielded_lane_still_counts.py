"""A run that gave its lane back still counts as holding one — AC4 of lg-carry-product-3560.

Releasing the AgentSlot is not safe unguarded. `tickets_holding_lanes` is the ONE
reader five admission / takeover / healing sites ask "is this ticket already in
the pool", and a yielded run answers *no* to it unless the reader is widened —
which is lg-workflow-integrity-645's defect re-opened: one ticket, two drivers,
one stage map, observed live with an external orchestration in one lane and a
builtin stage run for the same ticket in another.

Two of the five consumers branch on the TRUTHINESS of the returned list
(`queue_lanes.py:902`, `queue_refusals.py:158`), so mapping a yielded run to
`[]` fails OPEN: every assertion written `ticket.id in tickets_holding_lanes(...)`
still passes, because a dict with an empty-list value still contains the key.
These tests assert the VALUE, which is what kills that mutation.

The widening is at the one reader and nowhere else. Re-establishing the guard
per caller is how the defect happened the first time: two admission paths each
checking the column it happened to write.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    AgentSlot,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    QueueEntryKind,
    TicketState,
)
from loregarden.services.lane_count import store_lane_count
from loregarden.services.parallel_queue import ParallelQueueService, tickets_holding_lanes
from loregarden.services.queue_admission import QueueAdmissionService
from loregarden.services.queue_lane_yield import QueueLaneYielder
from loregarden.services.queue_refusals import refuse_second_lane
from sqlmodel import Session, select
from tests.factories import make_ticket, make_workspace

LANES = 6


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    return make_workspace(session, slug="yielded-lanes")


@pytest.fixture(name="lanes", autouse=True)
def lanes_fixture(session):
    store_lane_count(session, LANES)
    ParallelQueueService(session, max_concurrent=LANES).initialize_slots()
    return LANES


def _run(
    session: Session,
    workspace,
    *,
    slot: int | None = None,
    yielded_slot: int | None = None,
    status: OrchestrationRunStatus = OrchestrationRunStatus.RUNNING,
):
    """An orchestration holding lane `slot`, or yielded from `yielded_slot`."""
    ticket = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=status,
        last_seen_at=datetime.now(timezone.utc),
        yielded_slot_number=yielded_slot,
    )
    session.add(orch_run)
    session.commit()
    if slot is not None:
        row = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot)).one()
        row.is_available = False
        row.current_orchestration_run_id = orch_run.id
        row.assigned_at = datetime.now(timezone.utc)
        session.add(row)
        session.commit()
    return ticket, orch_run


def _head(session: Session, ticket) -> QueuedRun:
    """A lane entry at the head of a queue, as `refuse_second_lane` receives it."""
    entry = QueuedRun(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        slot_number=1,
        position=1,
        entry_kind=QueueEntryKind.ORCHESTRATION,
    )
    session.add(entry)
    session.commit()
    return entry


def test_a_yielded_run_maps_to_the_lane_number_it_yielded(session, workspace) -> None:
    """The value, not merely the key.

    `[]` would satisfy every `ticket in tickets_holding_lanes(...)` assertion in
    the suite while leaving the two truthiness consumers open — that is the
    mutation this asserts against.
    """
    ticket, _orch_run = _run(session, workspace, yielded_slot=5)

    holding = tickets_holding_lanes(session)

    assert holding.get(ticket.id) == [5]
    assert holding[ticket.id], "an empty list reads as 'holds no lane' to two of five consumers"


def test_a_yielded_run_and_a_held_lane_are_both_reported(session, workspace) -> None:
    """One ticket cannot legitimately be in both states, but the reader must not
    silently drop either — a yielded run beside an occupied lane is exactly the
    two-driver shape the guard exists to see."""
    occupant_ticket, _ = _run(session, workspace, slot=2)
    yielded_ticket, _ = _run(session, workspace, yielded_slot=4)

    holding = tickets_holding_lanes(session)

    assert holding.get(occupant_ticket.id) == [2]
    assert holding.get(yielded_ticket.id) == [4]


def test_a_run_holding_nothing_is_absent(session, workspace) -> None:
    """The other direction: a widened reader that named every live run would
    refuse every fresh admission."""
    ticket, _orch_run = _run(session, workspace)

    assert ticket.id not in tickets_holding_lanes(session)


def test_excluding_a_slot_never_hides_a_yielded_lane(session, workspace) -> None:
    """`exclude_slot` does not reach the yielded-lane arm, whatever number it names.

    It means "ignore the AgentSlot claim I myself just wrote", so it is about
    the two slot columns, which only the claimant writes. A yielded run's record
    is another run's `yielded_slot_number`; dropping it because the numbers
    coincide fails OPEN, and the numbers coincide by construction — yielding
    makes the lane `is_available` and `claim_free_slot` orders by `slot_number`,
    so a fresh admission is usually handed the lane just given back.

    This replaces `test_excluding_the_yielded_lane_lets_a_run_re_claim_it`,
    inherited from the round that wrote the defect. Its stated reason — "a
    re-claiming run asking about its own yielded lane must not refuse itself" —
    is not true of the code: `QueueLaneYielder.reclaim_lane` calls
    `claim_free_slot` directly and never reads `tickets_holding_lanes`, and none
    of the five `exclude_slot` callers is a re-claim.
    """
    ticket, _orch_run = _run(session, workspace, yielded_slot=3)

    assert tickets_holding_lanes(session, exclude_slot=3).get(ticket.id) == [3]
    assert tickets_holding_lanes(session, exclude_slot=6).get(ticket.id) == [3]


def test_a_second_lane_is_refused_while_the_first_is_yielded(session, workspace) -> None:
    """645's guard, asked of a yielded run: `queue_refusals.refuse_second_lane`
    is one of the two consumers that branches on the list being truthy."""
    ticket, _orch_run = _run(session, workspace, yielded_slot=5)
    head = _head(session, ticket)

    refused = refuse_second_lane(session, head, slot_number=1)

    assert refused is True
    session.expire_all()
    assert "one lane per ticket" in (session.get(QueuedRun, head.id).failure_reason or "")


def test_a_terminal_run_with_a_stale_yield_holds_no_lane(session, workspace) -> None:
    """A driver that died between the yield and the re-claim leaves the column
    set. Counting it forever would refuse the ticket's next run permanently — a
    repair worse than the defect. The lane itself is AC9's invariant's business;
    this reader answers for live occupancy only, exactly as it does for the two
    slot columns, which only a live run holds.
    """
    ticket, _orch_run = _run(
        session,
        workspace,
        yielded_slot=5,
        status=OrchestrationRunStatus.FAILED,
    )

    assert ticket.id not in tickets_holding_lanes(session)


def test_two_yielded_runs_for_one_ticket_report_both_lanes(session, workspace) -> None:
    """The return type is a list per ticket because a ticket holding two lanes is
    the state being guarded against, not an impossibility."""
    ticket = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)
    for number in (2, 4):
        session.add(
            OrchestrationRun(
                run_code=f"orch_{uuid4().hex[:6]}",
                ticket_id=ticket.id,
                workspace_id=workspace.id,
                status=OrchestrationRunStatus.RUNNING,
                last_seen_at=datetime.now(timezone.utc),
                yielded_slot_number=number,
            )
        )
    session.commit()

    assert sorted(tickets_holding_lanes(session).get(ticket.id) or []) == [2, 4]


def test_a_second_lane_is_refused_when_it_is_the_very_lane_that_was_yielded(
    session, workspace
) -> None:
    """645's guard must not fail open on the one lane it is most likely to be asked about.

    `exclude_slot` exists so a caller that has *already claimed* `slot_number`
    does not find its own claim and refuse itself — it is about the two AgentSlot
    columns, which only the claimant writes. A yielded run's record is not the
    caller's claim: it is another run's `yielded_slot_number`, and dropping it
    because the numbers coincide fails OPEN.

    And the numbers coincide by construction. Yielding makes the lane
    `is_available`, and `claim_free_slot` orders candidates by `slot_number`, so
    the lane a fresh admission is handed is typically the one just given back.
    Startup runs both the lane driver and `resume_interrupted_orchestrations`
    (queue_lanes.py:890), so a second admission for the same ticket is the very
    case the guard was written for — one ticket, two drivers, one stage map.
    """
    ticket, _orch_run = _run(session, workspace, yielded_slot=3)
    head = _head(session, ticket)

    refused = refuse_second_lane(session, head, slot_number=3)

    assert refused is True, (
        "the ticket's run is mid-yield and is coming back into lane 3; admitting a second "
        "driver into that lane is lg-workflow-integrity-645 re-opened"
    )


@pytest.mark.parametrize("yielded_lane", [1, 3, 6])
def test_admission_refuses_the_ticket_whose_own_run_is_mid_yield(
    session, workspace, yielded_lane
) -> None:
    """The widened reader is only a guard where something asks it, and
    `QueueAdmissionService._reserve` does not.

    This is the shape the yield itself creates. Yielding makes the lane
    `is_available`, so for the ticket's OWN next admission the pool is no longer
    full: `_reserve` takes the free-lane fast path (`claim_free_slot`) and
    returns `admitted=True` without ever consulting `tickets_holding_lanes`.
    Only a *queued* head reaches `queue_refusals.refuse_second_lane`, and a
    yielded run is precisely the case that stops the head from queueing.

    `_slot_held_by` above it is keyed on `orchestration_run_id`, which is
    lg-workflow-integrity-568's guard — one run, one slot. A second driver for
    the same ticket carries a different run id, so it does not apply.

    The consequence is 645 re-opened, and worse than before the yield: the lane
    handed to the second driver is by construction the one the waiting run is
    coming back to, because `claim_free_slot` orders by `slot_number` and the
    yielded lane is the one just freed. `QueueLaneYielder.reclaim_lane` then
    asks for `preferred=yielded_lane` and finds its own ticket's other driver in
    it. Parametrized over the lane so a fix cannot be special-cased to one.
    """
    ticket, orch_run = _run(session, workspace, slot=yielded_lane)
    # Fill every other lane, so the only free lane is the one about to be yielded
    # and the pool's state is unambiguous.
    for number in range(1, LANES + 1):
        if number != yielded_lane:
            _run(session, workspace, slot=number)

    yielded = QueueLaneYielder().yield_lane(session, orch_run.id)
    assert yielded == yielded_lane
    session.expire_all()
    assert tickets_holding_lanes(session).get(ticket.id) == [yielded_lane], (
        "precondition: the reader counts the yielded run (AC4's first half)"
    )

    reservation = QueueAdmissionService(session).reserve_orchestration(ticket)

    assert reservation.admitted is False, (
        f"a second orchestration for this ticket was admitted into lane "
        f"{reservation.slot_number} while the ticket's own run is mid-yield from lane "
        f"{yielded_lane}; the run re-claiming that lane now meets a second driver for "
        f"its own stage map, which is lg-workflow-integrity-645 re-opened"
    )
    session.expire_all()
    assert (
        session.exec(select(AgentSlot).where(AgentSlot.slot_number == yielded_lane))
        .one()
        .current_orchestration_run_id
        is None
    ), "the yielded lane was handed to a second driver for the same ticket"
