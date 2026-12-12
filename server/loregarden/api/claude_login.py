from fastapi import APIRouter, Depends
from loregarden.api.operation_inputs import OperationBody
from loregarden.api.operation_routes import refusal, run_rest_operation
from loregarden.db.session import get_session
from loregarden.services.claude_login import ClaudeLoginNotRunning
from loregarden.services.operations import OperationId
from sqlmodel import Session

router = APIRouter(prefix="/claude-login", tags=["claude-login"])

# Nothing waiting for a code or a cancel is the login's state, not a bad request.
_NOT_RUNNING = {ClaudeLoginNotRunning: refusal(409)}


class LoginCodeRequest(OperationBody, operation=OperationId.CLAUDE_LOGIN_CODE):
    """The code the manual sign-in page shows."""


@router.get("")
def read_claude_login(session: Session = Depends(get_session)) -> dict[str, object]:
    """Whether Claude Code is logged in, and the state of a login started here."""
    return run_rest_operation(session, OperationId.CLAUDE_LOGIN, {})


@router.post("/start")
def start_claude_login(session: Session = Depends(get_session)) -> dict[str, object]:
    """Run `claude auth login`: it opens the browser and waits for the sign-in."""
    return run_rest_operation(session, OperationId.CLAUDE_LOGIN_START, {})


@router.post("/code")
def submit_claude_login_code(
    body: LoginCodeRequest, session: Session = Depends(get_session)
) -> dict[str, object]:
    return run_rest_operation(
        session, OperationId.CLAUDE_LOGIN_CODE, body.model_dump(), refusals=_NOT_RUNNING
    )


@router.post("/cancel")
def cancel_claude_login(session: Session = Depends(get_session)) -> dict[str, object]:
    return run_rest_operation(session, OperationId.CLAUDE_LOGIN_CANCEL, {}, refusals=_NOT_RUNNING)
