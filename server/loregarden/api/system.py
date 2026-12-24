from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from loregarden.api.operation_inputs import OperationQuery
from loregarden.api.operation_routes import run_rest_operation
from loregarden.config import settings
from loregarden.db.session import get_session
from loregarden.services.operations import OperationId
from loregarden.services.path_browser import (
    list_browse,
    list_import_browse,
    normalize_browse_target,
)
from loregarden.services.running_version import RunningVersion
from loregarden.services.self_improve_restart import (
    ReloadBlockedError,
    evaluate_reload_readiness,
    evaluate_self_improve_restart,
    trigger_reload,
)
from loregarden.services.server_update import ServerUpdate
from sqlmodel import Session

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/browse")
def browse_directory(path: str | None = None) -> dict:
    try:
        target = normalize_browse_target(path, repo_root=settings.repo_root)
        return list_browse(target, repo_root=settings.repo_root)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/browse-import")
def browse_import_directory(path: str | None = None) -> dict:
    try:
        target = normalize_browse_target(path, repo_root=settings.repo_root)
        return list_import_browse(target, repo_root=settings.repo_root)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/self-improve-restart")
def self_improve_restart_status(
    workspace: str = Query(default="loregarden"),
    session: Session = Depends(get_session),
) -> dict:
    """Report whether the dev server can restart after a human-triage handoff."""
    try:
        return evaluate_self_improve_restart(session, workspace_slug=workspace)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/reload")
def reload_status(
    workspace: str = Query(default="loregarden"),
    session: Session = Depends(get_session),
) -> dict:
    """Whether working-tree changes can be brought into the running server now."""
    try:
        return evaluate_reload_readiness(session, workspace_slug=workspace)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/reload", status_code=202)
def reload_server(
    workspace: str = Query(default="loregarden"),
    session: Session = Depends(get_session),
) -> dict:
    """Bring working-tree changes into the running server by touching the sentinel.

    The reload kills this worker, so the response may never reach the caller — poll
    /health until it answers rather than waiting on this request.
    """
    try:
        return trigger_reload(session, workspace_slug=workspace)
    except ReloadBlockedError as exc:
        raise HTTPException(409, detail={"message": str(exc), **exc.detail}) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class VersionQuery(OperationQuery, operation=OperationId.RUNNING_VERSION):
    """The commit the page was served at, to check against main."""


@router.get("/version")
def version(
    query: Annotated[VersionQuery, Query()], session: Session = Depends(get_session)
) -> RunningVersion:
    """Which commit the server booted on and the page loaded, each against main."""
    return run_rest_operation(session, OperationId.RUNNING_VERSION, query.model_dump())


@router.get("/update")
def update(session: Session = Depends(get_session)) -> ServerUpdate:
    """Whether a landed change is about to restart the server, and what that pauses."""
    return run_rest_operation(session, OperationId.SERVER_UPDATE, {})
