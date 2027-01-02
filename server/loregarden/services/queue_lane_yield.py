"""The lane half of a capacity wait, kept above the capacity modules that use it.

`capacity/lane_yield.py` defines the contract and the context manager; this
module is the one implementation, and importing it installs it. The direction is
the same one `queue_dispatch` documents — a coordinator drives the queue, the
queue does not drive the coordinator — and the registry is required rather than
stylistic: measured, `import loregarden.services.parallel_queue` transitively
loads both `orchestration_capacity` and `gates.gate_runner`, while none of those
loads `parallel_queue`. An import from the capacity side to here would close the
cycle; resolving the yielder at runtime is what breaks it.

`queue_dispatch` imports this module for the side effect, so every process that
can start work can also give a lane back.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from loregarden.models.domain import AgentSlot, OrchestrationRun
from loregarden.services.capacity.lane_yield import set_lane_yielder
from loregarden.services.parallel_queue import claim_free_slot
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


class QueueLaneYielder:
    """Releases an orchestration's `AgentSlot` and claims one back.

    Satisfies `capacity.lane_yield.LaneYielder`. Both halves write
    `OrchestrationRun.yielded_slot_number`, because that column is what keeps the
    run counted as a lane holder while it has no lane
    (`parallel_queue.tickets_holding_lanes`) — set it in the same transaction as
    the release, or there is a window in which the ticket could be admitted
    twice.
    """

    def yield_lane(self, session: Session, orchestration_run_id: str) -> int | None:
        orch_run = session.get(OrchestrationRun, orchestration_run_id)
        if orch_run is None:
            return None
        slot = session.exec(
            select(AgentSlot).where(AgentSlot.current_orchestration_run_id == orchestration_run_id)
        ).first()
        if slot is None:
            # A CLI run, a detached process, or a run not yet bound to a lane.
            # Nothing to give back, and claiming "any free lane" for it on the
            # way out would hand a lane to something never in the pool.
            return None

        number = slot.slot_number
        orch_run.yielded_slot_number = number
        session.add(orch_run)
        release_lane(session, slot)
        session.commit()
        logger.info(
            "Run %s gave lane %d back while it waits for capacity",
            orch_run.run_code,
            number,
        )
        return number

    def reclaim_lane(
        self, session: Session, orchestration_run_id: str, *, preferred: int | None
    ) -> int | None:
        orch_run = session.get(OrchestrationRun, orchestration_run_id)
        if orch_run is None or preferred is None:
            # `preferred is None` is a caller that held no lane on the way in.
            # It must not come out of the wait holding one it never had.
            return None

        slot = claim_free_slot(session, preferred=preferred)
        if slot is None:
            return None

        slot.current_orchestration_run_id = orchestration_run_id
        slot.current_run_id = None
        session.add(slot)
        orch_run.yielded_slot_number = None
        session.add(orch_run)
        session.commit()
        if slot.slot_number != preferred:
            logger.info(
                "Run %s came back into lane %d; lane %d had filled behind it",
                orch_run.run_code,
                slot.slot_number,
                preferred,
            )
        return slot.slot_number


def release_lane(session: Session, slot: AgentSlot) -> None:
    """Mark a lane free without committing: the caller's transaction owns it.

    `parallel_queue.release_slot` is the same three writes plus a commit; this
    one is called inside the yield's single transaction so the lane and the
    `yielded_slot_number` that accounts for it land together.
    """
    slot.is_available = True
    slot.current_run_id = None
    slot.current_orchestration_run_id = None
    slot.released_at = datetime.now(timezone.utc)
    session.add(slot)


set_lane_yielder(QueueLaneYielder())
