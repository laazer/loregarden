"""API endpoints for queue management and reordering."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from loregarden.db.session import get_session
from loregarden.models.domain import QueuedRun, QueuePosition
from loregarden.services.parallel_queue import ParallelQueueService
from loregarden.websocket_events import (
    QUEUE_TOPIC,
    emit_error,
    emit_execution_update,
)
from sqlalchemy import or_
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/parallel/queue", tags=["queue"])


def _waiting_run_or_raise(session: Session, entry_or_run_id: str) -> QueuedRun:
    """The entry still waiting in line, by its own id or by the run it holds.

    404 when there is no such entry, 400 when it has already left the line,
    since only a waiting entry can be moved or promoted.

    Both ids, because an orchestration entry has no ``run_id`` until a lane
    reaches it — nothing runs on its behalf while it waits — so a lookup by run
    alone could not reach a single queued orchestration, and the board's Promote
    passes the row's `run_id`, which is "" for every one of them
    (lg-carry-product-3508).
    """
    queued_run = session.exec(
        select(QueuedRun).where(
            or_(QueuedRun.id == entry_or_run_id, QueuedRun.run_id == entry_or_run_id)
        )
    ).first()
    if not queued_run:
        raise HTTPException(status_code=404, detail="Queued run not found")
    if queued_run.status != QueuePosition.QUEUED:
        raise HTTPException(
            status_code=400,
            detail=f"Run is not queued (status: {queued_run.status.value})",
        )
    return queued_run


def _emit_entry_error(
    session: Session,
    entry_or_run_id: str,
    *,
    message: str,
    code: str,
    context: dict,
) -> None:
    """Tell the queue room an operation on this entry failed, if the entry is real.

    Swallows its own failure at `warning`: notifying the UI must not mask the
    original error, which every caller re-raises straight after this returns.
    """
    try:
        queued_run = session.exec(
            select(QueuedRun).where(
                or_(QueuedRun.id == entry_or_run_id, QueuedRun.run_id == entry_or_run_id)
            )
        ).first()
        if queued_run:
            emit_error(target_room=QUEUE_TOPIC, message=message, code=code, context=context)
    except Exception as emit_err:  # noqa: BLE001 - notifying the UI must not mask the original failure re-raised below
        logger.warning(f"Failed to emit error: {emit_err}")


@router.post("/{run_id}/reorder")
def reorder_queued_run(
    run_id: str = Path(...),
    new_position: int = Query(...),
    session: Session = Depends(get_session),
):
    """
    Reorder a queued run to a new position in the queue.

    Args:
        run_id: ID of the queued run to move
        new_position: New position in queue (1-indexed, 1 = first)

    Returns:
        {
            "status": "reordered",
            "run_id": str,
            "old_position": int,
            "new_position": int,
            "message": str,
        }
    """
    try:
        queued_run = _waiting_run_or_raise(session, run_id)

        old_position = queued_run.position

        # Validate new position against the one shared line — the queue is not
        # sliceable by workspace any more, so neither is a position in it.
        queue_stmt = select(QueuedRun).where(QueuedRun.status == QueuePosition.QUEUED)
        queued_runs = session.exec(queue_stmt).all()
        queue_length = len(queued_runs)

        if new_position < 1 or new_position > queue_length:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid position {new_position}. Queue length: {queue_length}",
            )

        # If position hasn't changed, return early
        if old_position == new_position:
            return {
                "status": "no_change",
                "run_id": run_id,
                "position": old_position,
                "message": f"Run already at position {old_position}",
            }

        # Reorder the queue
        _reorder_queue_internal(
            session,
            run_id,
            old_position,
            new_position,
        )

        logger.info(f"Reordered run {run_id} from position {old_position} to {new_position}")

        emit_execution_update()

        return {
            "status": "reordered",
            "run_id": run_id,
            "old_position": old_position,
            "new_position": new_position,
            "message": f"Run moved from position {old_position} to {new_position}",
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error reordering queue: {e}", exc_info=True)

        _emit_entry_error(
            session,
            run_id,
            message=f"Failed to reorder run: {str(e)}",
            code="QUEUE_REORDER_ERROR",
            context={"run_id": run_id, "new_position": new_position},
        )

        raise HTTPException(status_code=500, detail=str(e)) from e


def _reorder_queue_internal(
    session: Session,
    run_id: str,
    old_position: int,
    new_position: int,
) -> None:
    """
    Internal function to reorder positions in the shared queue.

    Args:
        session: Database session
        run_id: The entry's own id, or the id of the run it holds
        old_position: Current position
        new_position: Target position
    """
    # Get all queued runs ordered by position
    stmt = (
        select(QueuedRun)
        .where(QueuedRun.status == QueuePosition.QUEUED)
        .order_by(QueuedRun.position)
    )

    queued_runs = session.exec(stmt).all()
    # Under both ids, because a queued orchestration has no run to be named by
    # (lg-carry-product-3508) while the existing callers name runs.
    queue_dict = {qr.id: qr for qr in queued_runs}
    queue_dict.update({qr.run_id: qr for qr in queued_runs if qr.run_id})

    # Perform reorder logic
    if old_position < new_position:
        # Moving down: runs between old and new move up
        for qr in queued_runs:
            if old_position < qr.position <= new_position:
                qr.position -= 1
                session.add(qr)
    else:
        # Moving up: runs between new and old move down
        for qr in queued_runs:
            if new_position <= qr.position < old_position:
                qr.position += 1
                session.add(qr)

    # Set target run to new position
    target_run = queue_dict[run_id]
    target_run.position = new_position
    session.add(target_run)

    session.commit()

    logger.debug(f"Queue reordered: run {run_id} from pos {old_position} to {new_position}")


@router.get("/info")
def get_queue_info(
    session: Session = Depends(get_session),
):
    """
    Get detailed information about the shared queue.

    Returns:
        {
            "queue_length": int,
            "max_position": int,
            "runs": [
                {
                    "run_id": str,
                    "ticket_id": str,
                    "position": int,
                    "wait_seconds": int,
                },
                ...
            ],
            "estimated_clear_time_seconds": int,
        }
    """
    try:
        queue_service = ParallelQueueService(session)

        # Get queue data
        queued_runs = queue_service.get_queued_runs()
        active_runs = queue_service.get_active_runs()

        # Calculate estimated clear time
        # Assume 5 minutes per active run, 5 minutes per queued run
        active_time = len(active_runs) * 300
        queued_time = len(queued_runs) * 300
        estimated_clear = active_time + queued_time

        return {
            "queue_length": len(queued_runs),
            "max_position": len(queued_runs),
            "runs": queued_runs,
            "active_runs_count": len(active_runs),
            "estimated_clear_time_seconds": estimated_clear,
        }

    except Exception as e:
        logger.error(f"Error getting queue info: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e)) from e


def _move_to_lane_front(session: Session, entry: QueuedRun) -> int:
    """Put ``entry`` first in its own lane, keeping the order of the rest.

    Positions are ordered *within a lane* (`QueuedRun.position`), so this
    renumbers that lane alone rather than going through the shared-queue
    reorder, whose bounds are the whole line.
    """
    peers = session.exec(
        select(QueuedRun)
        .where(
            QueuedRun.status == QueuePosition.QUEUED,
            QueuedRun.slot_number == entry.slot_number,
        )
        .order_by(QueuedRun.position)
    ).all()
    ordered = [entry] + [peer for peer in peers if peer.id != entry.id]
    for position, peer in enumerate(ordered, start=1):
        peer.position = position
        session.add(peer)
    session.commit()
    return entry.position


@router.post("/{run_id}/promote")
def promote_run(
    run_id: str = Path(...),
    session: Session = Depends(get_session),
):
    """
    Manually promote a queued run to available slot (if any).

    Args:
        run_id: ID of queued run to promote

    Returns:
        {
            "status": "promoted" | "no_slots",
            "message": str,
            "promoted_run": {...} (if promoted),
        }
    """
    try:
        queued_run = _waiting_run_or_raise(session, run_id)

        # A lane entry names a ticket and no run: `ParallelQueueService` must
        # refuse to promote one into a slot (`owned_by_shared_queue` — claiming
        # a slot for `run_id=None` dispatches nothing and strands the lane), and
        # `QueueLaneService.start_lane_head` starts whatever is at the front of
        # its lane. So "promote" means what the control says it means — move it
        # to the front of its lane — and the lane starts it when it frees
        # (lg-carry-product-3508).
        if not queued_run.run_id:
            position = _move_to_lane_front(session, queued_run)
            logger.info(
                "Moved lane entry %s to the front of lane %s",
                queued_run.id,
                queued_run.slot_number,
            )
            emit_execution_update()
            return {
                "status": "moved_to_front",
                "message": (
                    f"First in lane {queued_run.slot_number}; it starts when that lane frees"
                ),
                "promoted_run": {
                    "entry_id": queued_run.id,
                    "slot_number": queued_run.slot_number,
                    "position": position,
                },
            }

        # Promote this specific run. Passing run_id matters: without it the
        # service promotes the head of the queue, which would start the wrong
        # run and still report failure back to the caller.
        queue_service = ParallelQueueService(session)
        promoted = queue_service.promote_from_queue(run_id=queued_run.run_id)

        if not promoted:
            return {
                "status": "no_slots",
                "message": "No available slots for promotion",
            }

        logger.info(f"Manually promoted run {run_id}")

        return {
            "status": "promoted",
            "message": f"Run promoted to slot {promoted['slot_number']}",
            "promoted_run": promoted,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error promoting run: {e}", exc_info=True)

        _emit_entry_error(
            session,
            run_id,
            message=f"Failed to promote run: {str(e)}",
            code="QUEUE_PROMOTION_ERROR",
            context={"run_id": run_id},
        )

        raise HTTPException(status_code=500, detail=str(e)) from e
