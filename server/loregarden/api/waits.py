"""The Schedule page's reads and its one write of its own on waits
(lg-living-map-3462); both run operations (`wait_operations.py`).

Moving a wait's date and editing its reason go through the ticket PATCH, which
replaces a parked ticket's wait (`ticket_manual_edit`). Waking a ticket now is
its own call, so it settles the wait `woken` through the same door the wake
sweep uses rather than reading as a person clearing it.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.services.operations import OperationId
from sqlmodel import Session

router = APIRouter(tags=["waits"])


@router.get("/workspaces/{slug}/waiting")
def get_waiting_board(slug: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    return run_rest_operation(session, OperationId.WAITING_BOARD, {"workspace_slug": slug})


@router.post("/waits/{wait_id}/wake")
def wake_now(wait_id: str, session: Session = Depends(get_session)) -> dict[str, str]:
    return run_rest_operation(session, OperationId.WAIT_WAKE, {"wait_id": wait_id})
