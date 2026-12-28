"""The operator's switch for nightly canaries on every workspace, from Settings.

Its own prefix rather than `/canaries/setting`, which a workspace named
`setting` would collide with under `/canaries/{slug}`. Each route runs an
operation (`canary_operations`).
"""

from fastapi import APIRouter, Depends
from loregarden.api.operation_inputs import OperationBody
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.services.canary_settings import NightlyCanarySetting
from loregarden.services.operations import OperationId
from sqlmodel import Session

router = APIRouter(prefix="/canary-setting", tags=["canaries"])


class CanarySettingRequest(OperationBody, operation=OperationId.CANARY_SETTING_SET):
    """Turn nightly canaries on or off for every workspace."""


@router.get("", response_model=NightlyCanarySetting)
def read_canary_setting(session: Session = Depends(get_session)) -> dict:
    """Whether nightly canaries run, and whether Settings or the environment says so."""
    return run_rest_operation(session, OperationId.CANARY_SETTING, {})


@router.put("", response_model=NightlyCanarySetting)
def set_canary_setting(body: CanarySettingRequest, session: Session = Depends(get_session)) -> dict:
    """Store the operator's choice; the next reconciliation pass obeys it."""
    return run_rest_operation(session, OperationId.CANARY_SETTING_SET, body.model_dump())
