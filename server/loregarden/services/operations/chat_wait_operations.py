"""A chat wait's log, as an operation: the wait card's log modal reads it.

Takes a wait id, never a path, so the only file it can read is one a wait
registered. The read itself is `chat_wait.read_wait_log`.
"""

from __future__ import annotations

from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.services.chat_wait import WaitLog, read_wait_log
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, Field
from sqlmodel import Session


class WaitNotFound(LookupError):
    """No chat wait has this id."""


class WaitLogUnreadable(Exception):
    """The wait's log exists but could not be read."""


class WaitLogQuery(BaseModel):
    wait_id: str = Field(description="The chat wait whose log to read.")


def _wait_log(session: Session, args: WaitLogQuery, _caller: Caller) -> WaitLog:
    wait = session.get(ChatWait, args.wait_id)
    if wait is None:
        raise WaitNotFound(f"No chat wait {args.wait_id}")
    try:
        return read_wait_log(wait)
    except OSError as exc:
        raise WaitLogUnreadable(f"Could not read {wait.log_path}: {exc.strerror or exc}") from exc


CHAT_WAIT_OPERATIONS = (
    Operation(
        id=OperationId.CHAT_WAIT_LOG,
        effect=Effect.READ,
        args=WaitLogQuery,
        handler=_wait_log,
        unavailable_on={
            Transport.MCP: "the agent that registered the wait wrote its log and reads "
            "the file itself",
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
)
