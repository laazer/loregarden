"""The rows a builtin orchestration leaves behind when its driver stops.

Shared by the repro in `test_open_defect_repros.py` and by the two permanent
suites (`test_driver_presence.py`, `test_driverless_lane_reclaim.py`), so the
shape those three argue about cannot drift apart between them.

**Built from real rows**, read read-only from `data/loregarden.db` at
2027-01-01T22:21Z, not from a shape written from memory:

* The incident, orch_e5a94e (lg-carry-product-3506, 2026-12-25): `driver`
  `builtin_autopilot`, `external_harness` NULL, `started_at` 12:15:33, one
  child agent run (run_33846a, stage `spec`) SUCCEEDED at 12:22:46, the ticket
  on its terminal `done` stage, and the row still `running` 21m41s later.
* The lane it held: `agent_slots` binds `current_orchestration_run_id` and
  leaves `current_run_id` NULL, with `released_at` a stale stamp from the lane's
  *previous* release rather than NULL — slot 4 reads
  (`is_available=0`, orch id set, run id NULL, released_at 20:22:59, assigned_at
  20:23:44) while holding a live run. `_pin_lane` reproduces that, because a
  fixture that left `released_at` NULL would not be the row the sweep meets.
* The near miss, orch_ed06e0, live at the moment of reading: RUNNING,
  non-harness builtin, **zero** unfinished agent runs, its last child finished
  at 22:11:28 — ten minutes, five times DRIVER_GRACE — ticket on its `done`
  stage, holding slot 4, and entirely healthy: its driver was inside the
  landing, renewing `last_seen_at` at 22:20:49. By every column the incident
  row and this one are the same row. `live_near_miss` is that row, and what
  separates it from the incident is the one fact neither carries: whether a
  thread of this process is inside `BuiltinOrchestrator.execute` for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from loregarden.models.domain import (
    AgentSlot,
    ExternalHarness,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session, select
from tests.factories import make_agent_run

#: The terminal, agentless stage of the template `tests.test_auto_mode_subtree`
#: builds — the shape of every seeded workflow's last stage, and the stage
#: lg-carry-product-3506 sat on (`workflow_stage_key = done`).
TERMINAL_STAGE = "done"

#: How long orch_e5a94e had been RUNNING when the pin was measured. Used to age
#: `started_at` past the adoption window; never asserted — the pin's length is
#: not what a test pins (AC4).
SINCE_START = timedelta(minutes=35)

#: How long before the sweep the incident's last agent run finished: run_33846a
#: at 12:22:46 against a sweep that did not come until 12:44:27.
CHILD_FINISHED_AGO = timedelta(minutes=21, seconds=41)


@dataclass
class DriverlessShape:
    """The four rows of the observed shape, each readable on its own."""

    ticket: Ticket
    run: OrchestrationRun
    slot: AgentSlot | None


def now() -> datetime:
    """Read per call: the predicates read the real clock, so a time captured at
    import drifts past the grace while xdist works through earlier tests."""
    return datetime.now(timezone.utc)


def make_orchestration(
    session: Session,
    ticket: Ticket,
    *,
    run_code: str = "orch_e5a94e",
    status: OrchestrationRunStatus = OrchestrationRunStatus.RUNNING,
    started_ago: timedelta = SINCE_START,
    renewed_ago: timedelta | None = None,
    external: ExternalHarness | None = None,
    yielded_slot_number: int | None = None,
) -> OrchestrationRun:
    """One orchestration row, by the columns that decide liveness.

    `renewed_ago` defaults to the start: the incident's driver renewed at stage
    boundaries only, and the boundary it stopped at was its last.
    """
    started = now() - started_ago
    run = OrchestrationRun(
        run_code=run_code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=status,
        driver=OrchestrationDriver.BUILTIN_AUTOPILOT,
        started_at=started,
        created_at=started,
        last_seen_at=started if renewed_ago is None else now() - renewed_ago,
        external_harness=external,
        yielded_slot_number=yielded_slot_number,
        auto_approve=True,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def make_child_run(
    session: Session,
    run: OrchestrationRun,
    *,
    status: RunStatus = RunStatus.SUCCEEDED,
    finished_ago: timedelta | None = CHILD_FINISHED_AGO,
    stage_key: str = TERMINAL_STAGE,
    run_code: str = "run_33846a",
) -> None:
    """The agent run under it, already terminal and already correct.

    `stage_key` defaults to the terminal stage so `_terminal_stage_owes_a_landing`
    holds — the run that owes the landing. The incident's own last run named
    `spec`; the suites cover both, because which stage it named must not decide
    whether the orchestration is reaped.
    """
    make_agent_run(
        session,
        workspace_id=run.workspace_id,
        ticket_id=run.ticket_id,
        orchestration_run_id=run.id,
        run_code=run_code,
        status=status,
        stage_key=stage_key,
        finished_at=None if finished_ago is None else now() - finished_ago,
    )


def park_on_terminal_stage(session: Session, ticket: Ticket) -> None:
    """Leave the ticket where a passing run leaves it: terminal stage, PENDING.

    That PENDING is deliberate — the terminal stage's DONE is the landing's to
    write — and it is what `_terminal_stage_owes_a_landing` reads to authorise
    one more pass of the loop, the pass that never came.
    """
    orch = OrchestrationService(session)
    instance, stages = orch._resolve_stages(ticket)
    assert instance is not None, "the ticket has no workflow instance to park on"
    set_stage_status(ticket, instance, stages, TERMINAL_STAGE, StageStatus.PENDING)
    ticket.workflow_stage_key = TERMINAL_STAGE
    ticket.workflow_stage_status = StageStatus.PENDING
    session.add(ticket)
    session.add(instance)
    session.commit()
    session.refresh(ticket)


def pin_lane(session: Session, run: OrchestrationRun, *, slot_number: int = 4) -> AgentSlot:
    """Bind a seeded lane to this orchestration, column for column as the live row.

    Updates a seeded slot rather than inserting one: slot numbers are unique and
    a lane a test invented is not the pool the queue reads.
    """
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot_number)).one()
    slot.is_available = False
    slot.current_orchestration_run_id = run.id
    # NULL on the live row: admission binds the orchestration, not the agent run.
    slot.current_run_id = None
    slot.assigned_at = run.started_at
    # A stale stamp from the lane's previous release, as slot 4 carries.
    slot.released_at = run.started_at - timedelta(seconds=45)
    session.add(slot)
    session.commit()
    session.refresh(slot)
    return slot


def observed_shape(session: Session, ticket: Ticket, *, lane: bool = True) -> DriverlessShape:
    """The whole of AC4's shape: the run, its settled child, the parked stage, the lane."""
    run = make_orchestration(session, ticket)
    make_child_run(session, run)
    park_on_terminal_stage(session, ticket)
    slot = pin_lane(session, run) if lane else None
    return DriverlessShape(ticket=ticket, run=run, slot=slot)


def live_near_miss(session: Session, ticket: Ticket) -> DriverlessShape:
    """orch_ed06e0 as it read live: the incident's columns, on a healthy run.

    Quiet on child finishes for five times DRIVER_GRACE, no agent run in
    flight, RUNNING, non-harness, on its terminal stage, holding a lane — and
    its driver was inside the landing the whole time. The only separating fact
    is the registry, which the caller holds.
    """
    run = make_orchestration(
        session,
        ticket,
        run_code="orch_ed06e0",
        started_ago=timedelta(hours=2),
        renewed_ago=timedelta(seconds=45),
    )
    make_child_run(
        session, run, finished_ago=timedelta(minutes=10), run_code="run_78c492", stage_key="gate"
    )
    park_on_terminal_stage(session, ticket)
    return DriverlessShape(ticket=ticket, run=run, slot=pin_lane(session, run))
