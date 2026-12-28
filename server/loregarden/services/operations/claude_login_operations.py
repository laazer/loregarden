"""Claude Code's interactive login, as operations the Settings dialog runs.

The login itself is `services/claude_login.py`. Only REST offers these: a
person signs in to claude.ai in their own browser, which an agent cannot do.
"""

from __future__ import annotations

from loregarden.services import claude_login
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, Field
from sqlmodel import Session

_PERSON_ONLY = {
    Transport.MCP: "a person signs in to claude.ai in their own browser; an agent cannot",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}


class NoArgs(BaseModel):
    """Takes nothing."""


class LoginCode(BaseModel):
    code: str = Field(description="The code the manual sign-in page shows.")


def _response(session: dict[str, object]) -> dict[str, object]:
    # A login in flight has nothing new to report from `auth status`; skip the subprocess.
    status = None if session["phase"] == "waiting" else claude_login.claude_auth_status().as_dict()
    return {"status": status, "session": session}


def _read(_session: Session, _args: NoArgs, _caller: Caller) -> dict[str, object]:
    return _response(claude_login.login_state())


def _start(_session: Session, _args: NoArgs, _caller: Caller) -> dict[str, object]:
    return _response(claude_login.start_login())


def _submit_code(_session: Session, args: LoginCode, _caller: Caller) -> dict[str, object]:
    return _response(claude_login.submit_code(args.code))


def _cancel(_session: Session, _args: NoArgs, _caller: Caller) -> dict[str, object]:
    return _response(claude_login.cancel_login())


CLAUDE_LOGIN_OPERATIONS = (
    Operation(
        id=OperationId.CLAUDE_LOGIN,
        effect=Effect.READ,
        args=NoArgs,
        handler=_read,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.CLAUDE_LOGIN_START,
        effect=Effect.WRITE,
        args=NoArgs,
        handler=_start,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.CLAUDE_LOGIN_CODE,
        effect=Effect.WRITE,
        args=LoginCode,
        handler=_submit_code,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.CLAUDE_LOGIN_CANCEL,
        effect=Effect.WRITE,
        args=NoArgs,
        handler=_cancel,
        unavailable_on=_PERSON_ONLY,
    ),
)
