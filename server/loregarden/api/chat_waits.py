"""A chat wait's log, for the "Waiting on background work" card's log modal.

Takes a wait id, never a path: the file read is the one the wait registered.
`def`, not `async def`: it reads a file, and a blocking call in an async
handler stalls the event loop for everyone.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.services.chat_wait import WaitLog
from loregarden.services.operations import OperationId
from sqlmodel import Session

router = APIRouter(prefix="/chat-waits", tags=["chat-waits"])


@router.get("/{wait_id}/log", response_model=WaitLog)
def wait_log(wait_id: str, session: Session = Depends(get_session)) -> WaitLog:
    return run_rest_operation(session, OperationId.CHAT_WAIT_LOG, {"wait_id": wait_id})
