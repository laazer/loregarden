"""The scenario's occupied lanes: who is working right now, at production's shape.

The Machine Floor draws one character per entry of `/api/parallel/status`'s
`active_runs`, so a jest test has to render it over the API's own response — and
until this module the scenario held **zero** `AgentSlot` rows and **zero**
running runs, so that response was an empty board and a fixture of it would have
proved nothing.

**Measured read-only 2026-11-27:** `lane_count` **6** (the default is 3, the
ceiling `MAX_LANE_COUNT` is 12), six slots, **two** occupied, in two different
workspaces, with `last_seen_at` populated on 559 of 561 runs — so one of the two
occupants here carries no stamp, which is the Floor's *unknown* reading, and the
other is seconds old.

Production's shape, not the ceiling. CLAUDE.md: "a scenario that disagrees with
production is worse than none." The ceiling (12) belongs to the jest test, which
fans this fixture's own two run shapes out to twelve entries.

Both occupant kinds are here — a lane running a whole ticket and a single-stage
run — because `_occupant_card` builds two different cards and a fixture holding
only one never exercises the other. The lane holds the *later-numbered* slot
with the *earlier* claim, so the recorded order is the claim order and not the
slot order: that is the promise `get_active_runs` makes and the Floor's stable
desks depend on.

Split from `prod_shape` (near its size cap); `build_prod_shape` calls it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from pydantic import BaseModel
from sqlmodel import Session, select

from loregarden.models.domain import (
    AgentSlot,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    TicketState,
    utcnow,
)
from loregarden.services.lane_count import store_lane_count
from loregarden.services.slot_pool import fit_slot_pool
from loregarden.testing.factories import make_agent_run, make_orchestration_run


class LaneShape(BaseModel):
    measured: str
    #: The configured lane count, and so the number of slots.
    lanes: int
    #: Slots held right now.
    occupied: int


LANE_CALIBRATION = LaneShape(measured="2026-11-27 (live, read-only)", lanes=6, occupied=2)

#: Which slots the two occupants hold. Deliberately not 1 and 2: a slot's number
#: is reused and says nothing about when its claim was made, and the lane below
#: claimed its slot first while sitting in the higher-numbered one.
_LANE_SLOT = 5
_STAGE_SLOT = 2


def add_lane_shape(
    session: Session,
    tickets: list[tuple[str, str, str, object, str | None]],
    shape_id: Callable[[str, int | str], str],
) -> int:
    """Six lanes with two held, over ``tickets`` (slug, id, external id, …).

    Returns the number of occupied slots.
    """
    store_lane_count(session, LANE_CALIBRATION.lanes)
    fit_slot_pool(session, LANE_CALIBRATION.lanes)

    lane_ticket = _first_ticket(session, tickets, "loregarden")
    stage_ticket = _first_ticket(session, tickets, "blobert")
    now = utcnow()

    # The lane: a whole ticket in flight, two stages deep. The card names the
    # newest run, and that run has never been renewed — the unknown reading.
    orch = make_orchestration_run(
        session,
        workspace_id=lane_ticket[0],
        ticket_id=lane_ticket[1],
        orchestration_run_id=shape_id("lane-orchestration", 0),
        run_code="ORCH-LANE-1",
        # A constructor argument, not an assignment: the repo-wide invariant in
        # `tests/test_orchestration_start_keys.py` lets exactly one module
        # assign an `OrchestrationRunStatus` to a `.status` attribute, and that
        # one module is the orchestration callback that releases the lane.
        status=OrchestrationRunStatus.RUNNING,
    )
    orch.current_stage_key = "implement"
    orch.started_at = now - timedelta(minutes=18)
    session.add(orch)
    session.commit()

    make_agent_run(
        session,
        workspace_id=lane_ticket[0],
        ticket_id=lane_ticket[1],
        run_id=shape_id("lane-run", 0),
        run_code="RUN-LANE-1",
        agent_id="spec",
        stage_key="spec",
        orchestration_run_id=orch.id,
        status=RunStatus.SUCCEEDED,
        started_at=now - timedelta(minutes=18),
        completed_at=now - timedelta(minutes=11),
        last_seen_at=now - timedelta(minutes=11),
    )
    make_agent_run(
        session,
        workspace_id=lane_ticket[0],
        ticket_id=lane_ticket[1],
        run_id=shape_id("lane-run", 1),
        run_code="RUN-LANE-2",
        agent_id="backend_implementer",
        stage_key="implement",
        orchestration_run_id=orch.id,
        status=RunStatus.RUNNING,
        started_at=now - timedelta(minutes=11),
        last_seen_at=None,
    )

    # The single-stage run: one stage of one ticket, in another workspace,
    # renewed seconds ago.
    make_agent_run(
        session,
        workspace_id=stage_ticket[0],
        ticket_id=stage_ticket[1],
        run_id=shape_id("stage-run", 0),
        run_code="RUN-STAGE-1",
        agent_id="verifier",
        stage_key="verify",
        status=RunStatus.RUNNING,
        started_at=now - timedelta(minutes=4),
        last_seen_at=now - timedelta(seconds=45),
    )

    _claim(
        session,
        _LANE_SLOT,
        assigned_at=now - timedelta(minutes=18),
        current_orchestration_run_id=orch.id,
    )
    _claim(
        session,
        _STAGE_SLOT,
        assigned_at=now - timedelta(minutes=4),
        current_run_id=shape_id("stage-run", 0),
    )
    return LANE_CALIBRATION.occupied


def _first_ticket(
    session: Session,
    tickets: list[tuple[str, str, str, object, str | None]],
    slug: str,
) -> tuple[str, str]:
    """(workspace id, ticket id) for that workspace's first scenario ticket.

    The list is built in a seeded order, so "first" is the same ticket on every
    build — the fixture's ids have to be reproducible or the recording never
    matches twice.
    """
    rows = [row for row in tickets if row[0] == slug]
    # A lane holds the ticket it is working, so prefer one that is in progress:
    # putting a live run on a `done` ticket is a scenario that disagrees with
    # production, and the Floor's rows read the ticket's own title and state.
    in_progress = [row for row in rows if row[3] == TicketState.IN_PROGRESS]
    for _slug, ticket_id, _external, _state, _parent in in_progress or rows:
        ticket = session.get(Ticket, ticket_id)
        if ticket is None or ticket.workspace_id is None:
            # Null only on an initiative, which the scenario never puts in this
            # list — so this is a scenario that changed shape, not a lane case.
            raise ValueError(f"scenario ticket {ticket_id} has no workspace")
        return (ticket.workspace_id, ticket_id)
    raise ValueError(f"the scenario has no {slug} ticket to put in a lane")


def _claim(
    session: Session,
    slot_number: int,
    *,
    assigned_at: datetime,
    current_run_id: str | None = None,
    current_orchestration_run_id: str | None = None,
) -> AgentSlot:
    """Hold one slot, as `QueueAdmissionService.bind` leaves it.

    Exactly one of the two occupant ids: a lane holds its slot through every
    stage of a ticket, a single-stage run holds one for its own run.
    """
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot_number)).one()
    slot.is_available = False
    slot.assigned_at = assigned_at
    slot.released_at = None
    slot.current_run_id = current_run_id
    slot.current_orchestration_run_id = current_orchestration_run_id
    session.add(slot)
    session.commit()
    return slot


__all__ = ["LANE_CALIBRATION", "LaneShape", "add_lane_shape"]
