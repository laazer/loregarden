"""How the orchestrator blocks a ticket on an exception that reached its run boundary.

Dispatched on the exception's type. A capacity failure means no agent ran, so the
block is the machine's (HARNESS), declared because the classifier's fallback for
a stage pointer is WORK (lg-milestone-that-1431). Anything else is the
orchestrator itself stopping, which no repair turn inside it can fix.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import singledispatch

from loregarden.models.domain import BlockKind, BlockOrigin, OrchestrationRun, Ticket
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.capacity.capacity_errors import CapacityUnavailable
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from sqlmodel import Session


@dataclass(frozen=True)
class BoundaryBlock:
    repair: RepairPolicy
    #: None leaves the kind to the message classifier.
    declared: BlockKind | None


@singledispatch
def boundary_block(exc: Exception) -> BoundaryBlock:
    return BoundaryBlock(
        RepairPolicy.withheld(
            f"The orchestrator itself stopped with {type(exc).__name__}; a repair "
            "turn runs inside the orchestrator, so this one is for a person."
        ),
        None,
    )


@boundary_block.register
def _(exc: CapacityUnavailable) -> BoundaryBlock:
    return BoundaryBlock(
        RepairPolicy.withheld(
            "No agent can free a full machine. This clears when the holders the "
            "message names finish, or a person releases one on Machine → Capacity."
        ),
        BlockKind.HARNESS,
    )


def block_at_run_boundary(
    session: Session,
    callbacks: OrchestrationCallbackService,
    orch_run: OrchestrationRun,
    ticket: Ticket,
    exc: Exception,
) -> None:
    """Block ``ticket`` on ``exc``, which reached the orchestrator's run boundary.

    Rolled back first: a failed flush leaves the session refusing every
    statement until it is, and blocking on it raised again, so the ticket was
    never blocked and sat at a finished stage with no driver
    (lg-workflow-integrity-3220). What the failed unit of work had not committed
    is discarded with it.
    """
    session.rollback()
    block = boundary_block(exc)
    callbacks.block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=block.repair,
        message=str(exc),
        declared=block.declared,
    )
