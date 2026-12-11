from fastapi import APIRouter, Depends, HTTPException
from loregarden.api.operation_inputs import OperationBody
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.models.domain import (
    Ticket,
    TicketState,
    WorkflowTemplate,
    Workspace,
    WorkspaceRuntimeSettings,
    WorkspaceRuntimeUpdate,
    WorkspaceTemplateUpdate,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.cli_settings import (
    VALID_CLI_ADAPTERS,
    get_ticket_orchestration_runtime,
    validated_effort_pins,
    workspace_cli_settings,
)
from loregarden.services.codex_model_availability import require_available_codex_model
from loregarden.services.operations import OperationId
from loregarden.services.runtime_options import runtime_options_payload
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_service import WorkflowService, resolve_workspace_stages
from loregarden.services.workspace_paths import (
    resolve_workspace_root,
    workspace_repo_exists,
)
from loregarden.services.workspace_repository import (
    RepositoryInspection,
    inspect_repo_path,
    inspect_workspace,
)
from sqlmodel import Session, select

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


def _template_slug(session: Session, workspace: Workspace) -> str:
    if not workspace.workflow_template_id:
        return ""
    tpl = session.get(WorkflowTemplate, workspace.workflow_template_id)
    return tpl.slug if tpl else ""


def _summary(session: Session, ws: Workspace) -> dict:
    tickets = session.exec(select(Ticket).where(Ticket.workspace_id == ws.id)).all()
    blocked = sum(1 for t in tickets if t.state == TicketState.BLOCKED)
    return {
        "id": ws.id,
        "slug": ws.slug,
        "name": ws.name,
        "repo_path": ws.repo_path,
        "repo_root": str(resolve_workspace_root(ws)),
        "repo_exists": workspace_repo_exists(ws),
        "repo_state": inspect_workspace(ws).state,
        "ticket_count": len(tickets),
        "blocked_count": blocked,
        "workflow_template_slug": _template_slug(session, ws),
        "archived_at": ws.archived_at.isoformat() if ws.archived_at else None,
        **workspace_cli_settings(ws).__dict__,
    }


def _workspace_or_404(session: Session, slug: str) -> Workspace:
    ws = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if not ws:
        raise HTTPException(404, "Workspace not found")
    return ws


@router.get("")
def list_workspaces(session: Session = Depends(get_session)) -> list[dict]:
    return [_summary(session, ws) for ws in session.exec(select(Workspace)).all()]


def _inspection(found: RepositoryInspection) -> dict:
    return {"repo_root": str(found.root), "state": found.state, "detail": found.detail}


@router.get("/repository-probe")
def probe_repository(path: str) -> dict:
    """What is at a would-be workspace path, and whether a repository can be created there."""
    return _inspection(inspect_repo_path(path))


@router.post("/{slug}/repository")
def create_workspace_repository(slug: str, session: Session = Depends(get_session)) -> dict:
    """Create, populate and commit the workspace's repository at its missing or empty path.

    One atomic creation, not the bootstrap ladder: the button that calls this is
    offered only on a row that says the repository is missing, so a second click
    keeps getting the 409 with what is actually at the path. The re-runnable
    report is `loregarden_bootstrap_workspace`'s answer to its MCP/CLI caller.
    """
    ws = _workspace_or_404(session, slug)
    created = run_rest_operation(
        session, OperationId.WORKSPACE_REPOSITORY_CREATE, {"workspace_slug": slug}
    )
    return {**_summary(session, ws), "follow_up": created.follow_up}


@router.post("/{slug}/archive")
def archive_workspace(slug: str, session: Session = Depends(get_session)) -> dict:
    """List the workspace apart from the active ones. Idempotent; keeps the first date."""
    ws = _workspace_or_404(session, slug)
    if ws.archived_at is None:
        ws.archived_at = utcnow()
        session.add(ws)
        session.commit()
        session.refresh(ws)
    return _summary(session, ws)


@router.post("/{slug}/restore")
def restore_workspace(slug: str, session: Session = Depends(get_session)) -> dict:
    """Return an archived workspace to the active list. Idempotent."""
    ws = _workspace_or_404(session, slug)
    if ws.archived_at is not None:
        ws.archived_at = None
        session.add(ws)
        session.commit()
        session.refresh(ws)
    return _summary(session, ws)


@router.get("/runtime-options")
def get_runtime_options(
    lmstudio_base_url: str = "",
    workspace: str = "",
    ticket: str = "",
    session: Session = Depends(get_session),
) -> dict:
    """Static Claude/Cursor catalogs + live LM Studio chat models when reachable.

    Optional ``lmstudio_base_url`` or ``workspace`` (slug) selects which LM Studio
    server to probe — otherwise the global default URL is used. ``workspace`` also
    resolves the ``effective`` block: the adapter/model/effort a run started now
    would actually use, which the pin selects alone cannot show. ``ticket`` (id)
    resolves it for that ticket's runs instead: its own runtime pin over its own
    workspace, whatever ``workspace`` says.
    """
    base_url = lmstudio_base_url.strip()
    ws: Workspace | None = None
    ticket_runtime: WorkspaceRuntimeSettings | None = None
    if ticket:
        ticket_row = session.get(Ticket, ticket)
        if not ticket_row:
            raise HTTPException(404, "Ticket not found")
        ws = workspace_for_ticket(session, ticket_row)
        ticket_runtime = get_ticket_orchestration_runtime(ticket_row)
    elif workspace.strip():
        ws = session.exec(select(Workspace).where(Workspace.slug == workspace.strip())).first()
    if not base_url and ws and ws.lmstudio_base_url:
        base_url = ws.lmstudio_base_url

    # Hand the connection back before discovery. Everything below shells out to
    # CLIs and calls a local HTTP server, and none of it reads the database: the
    # payload is built from ``ws`` plus environment and settings. A probe can
    # spend its entire budget before answering, 45s in OpenCode's case, and a
    # connection held across that is one more open for nothing. While the pool
    # had a ceiling, that is how every endpoint, ``/health`` included, began
    # failing with ``QueuePool limit of size 5 overflow 10 reached``.
    #
    # ``ws`` is detached from here on, which is safe to read: ``Workspace`` has
    # no relationships, so every attribute was loaded by the select above and
    # none of them can emit a lazy query.
    session.close()

    return runtime_options_payload(
        lmstudio_base_url=base_url, workspace=ws, ticket_runtime=ticket_runtime
    )


@router.get("/{slug}/runtime", response_model=WorkspaceRuntimeSettings)
def get_workspace_runtime(
    slug: str, session: Session = Depends(get_session)
) -> WorkspaceRuntimeSettings:
    ws = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if not ws:
        raise HTTPException(404, "Workspace not found")
    return WorkspaceRuntimeSettings(**workspace_cli_settings(ws).__dict__)


@router.patch("/{slug}/runtime", response_model=WorkspaceRuntimeSettings)
def update_workspace_runtime(
    slug: str,
    body: WorkspaceRuntimeUpdate,
    session: Session = Depends(get_session),
) -> WorkspaceRuntimeSettings:
    ws = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if not ws:
        raise HTTPException(404, "Workspace not found")
    if body.cli_adapter not in VALID_CLI_ADAPTERS:
        raise HTTPException(400, f"Invalid cli_adapter: {body.cli_adapter}")
    try:
        efforts = validated_effort_pins(body)
        codex_model = require_available_codex_model(body.codex_model)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    ws.cli_adapter = body.cli_adapter
    ws.claude_model = body.claude_model.strip()
    ws.cursor_model = body.cursor_model.strip()
    ws.codex_model = codex_model
    ws.lmstudio_base_url = body.lmstudio_base_url.strip()
    ws.lmstudio_model = body.lmstudio_model.strip()
    ws.opencode_model = body.opencode_model.strip()
    ws.claude_effort = efforts["claude_effort"]
    ws.cursor_effort = efforts["cursor_effort"]
    ws.lmstudio_effort = efforts["lmstudio_effort"]
    ws.opencode_effort = efforts["opencode_effort"]
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return WorkspaceRuntimeSettings(**workspace_cli_settings(ws).__dict__)


class WorkspaceCreateBody(OperationBody, operation=OperationId.WORKSPACE_CREATE):
    """A workspace to register: its slug, name, checkout path and workflow.

    Cut from the operation's own args model, so the modal cannot send a field
    the operation drops — and cannot grow one it does not have. There is no
    GitHub account here and no `create_github`: opting in is
    `loregarden_bootstrap_workspace`'s, from MCP or the CLI.
    """


@router.post("", status_code=201)
def create_workspace(
    body: WorkspaceCreateBody,
    session: Session = Depends(get_session),
) -> dict:
    """Register a workspace. Writes nothing on disk; `repo_path` need not exist yet."""
    return run_rest_operation(session, OperationId.WORKSPACE_CREATE, body.model_dump())


@router.patch("/{slug}/workflow")
def update_workspace_workflow(
    slug: str,
    body: WorkspaceTemplateUpdate,
    session: Session = Depends(get_session),
) -> dict:
    svc = WorkflowService(session)
    try:
        ws = svc.set_workspace_template(slug, body.workflow_template_slug)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "slug": ws.slug,
        "workflow_template_slug": body.workflow_template_slug,
    }


@router.get("/{slug}/workflow")
def get_workspace_workflow(slug: str, session: Session = Depends(get_session)) -> dict:
    ws = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if not ws:
        raise HTTPException(404, "Workspace not found")
    template, stages = resolve_workspace_stages(session, ws)
    if not template:
        return {"stages": [], "template_slug": "", "template_name": "", "transitions": []}
    from loregarden.services.workflow_routing import normalize_transitions_for_api

    return {
        "template_slug": template.slug,
        "template_name": template.name,
        "stages": [s.model_dump() for s in stages],
        "transitions": normalize_transitions_for_api(template.transitions_json),
    }
