from fastapi import APIRouter, Depends, HTTPException
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.models.domain import (
    Approval,
    ApprovalAction,
    ApprovalKind,
    ApprovalResolutionAction,
    ApprovalStatus,
    ArtifactKind,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services import approval_state
from loregarden.services.approval_views import (
    ApprovalHistoryItem,
    approval_history,
    approval_views,
)
from loregarden.services.hierarchy_service import collect_ticket_scope_ids
from loregarden.services.intervention_guard import guard_resolved_approval
from loregarden.services.operations import OperationId
from loregarden.services.orchestration import ApprovalService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.prepared_action import (
    PREPARED_ACTION_EVIDENCE_KIND,
    PreparedAction,
    run_prepared_action,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from pydantic import ValidationError
from sqlmodel import Session, col, select

router = APIRouter(prefix="/inbox", tags=["inbox"])


@router.get("/approvals")
def list_approvals(
    ticket_id: str | None = None,
    session: Session = Depends(get_session),
) -> list[dict]:
    query = select(Approval).where(Approval.status == ApprovalStatus.PENDING)
    if ticket_id:
        scope_ids = collect_ticket_scope_ids(session, ticket_id)
        query = query.where(col(Approval.ticket_id).in_(scope_ids))
    query = query.order_by(Approval.created_at.asc())
    approvals = session.exec(query).all()
    return approval_views(session, approvals)


@router.get("/approvals/history")
def list_approval_history(
    ticket_id: str,
    session: Session = Depends(get_session),
) -> list[ApprovalHistoryItem]:
    """What has already been decided on a ticket and its subtree, newest first."""
    if session.get(Ticket, ticket_id) is None:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")
    return approval_history(session, collect_ticket_scope_ids(session, ticket_id))


@router.post("/approvals/{approval_id}")
def resolve_approval(
    approval_id: str,
    body: ApprovalAction,
    session: Session = Depends(get_session),
) -> dict:
    svc = ApprovalService(session)
    try:
        if body.action == ApprovalResolutionAction.IGNORE:
            ignored = svc.ignore(approval_id, reason=body.response)
            guard_resolved_approval(session, ignored)
            return {"id": ignored.id, "status": ignored.status.value}
        if body.action == ApprovalResolutionAction.RECHECK:
            # Snapshot is probed server-side — never body.answers (clients send none,
            # and a forged answers-shaped snapshot could mark credentials available).
            result = svc.recheck(approval_id)
            rechecked = session.get(Approval, approval_id)
            return {
                "id": approval_id,
                # Approved once a recheck cleared something: the gate closed and
                # the stage continues. Still pending when nothing cleared.
                "status": (
                    rechecked.status.value
                    if rechecked is not None
                    else ApprovalStatus.PENDING.value
                ),
                "newly_assigned_action_keys": result.newly_assigned_action_keys,
            }
        if body.action == ApprovalResolutionAction.APPROVE:
            # Grantable authority must schedule a continuation, not mark the stage done.
            continuation = svc.approve_exit_action_gate(approval_id)
            if continuation is not None:
                approval = session.get(Approval, approval_id)
                status = (
                    approval.status.value if approval is not None else ApprovalStatus.PENDING.value
                )
                return {
                    "id": approval_id,
                    "status": status,
                    "newly_assigned_action_keys": continuation.newly_assigned_action_keys,
                }
        approved = body.action == ApprovalResolutionAction.APPROVE
        approval = svc.resolve(
            approval_id,
            approved=approved,
            answers=body.answers,
            response_text=body.response,
            always_allow=body.always_allow,
            allow_for_ticket=body.allow_for_ticket,
            allow_for_stage=body.allow_for_stage,
            route_to_stage_key=body.route_to_stage_key,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # A person decided it here, so a control-plane cause ends in its guard.
    guard_resolved_approval(session, approval)
    return {"id": approval.id, "status": approval.status.value}


def _runnable_human_action(
    session: Session, approval_id: str
) -> tuple[Approval, PreparedAction, Ticket, Workspace]:
    """Everything the runner needs, or the reason it cannot run.

    Split from the endpoint so each refusal stays a plain named check — this is
    the boundary where an agent-supplied payload becomes something the control
    plane executes, and it should read as a list of what must be true.
    """
    approval = session.get(Approval, approval_id)
    if not approval:
        raise HTTPException(404, "Approval not found")
    if approval.kind is not ApprovalKind.HUMAN_ACTION:
        raise HTTPException(400, "Not a human action")
    if approval.status is not ApprovalStatus.PENDING:
        raise HTTPException(400, f"Already {approval.status.value}")

    try:
        action = PreparedAction.model_validate_json(approval.tool_input_json or "{}")
    except ValidationError as exc:
        raise HTTPException(400, f"Approval carries no usable prepared action: {exc}") from exc
    if not action.is_runnable():
        raise HTTPException(
            400,
            f"Tier '{action.tier.value}' is not runnable here — only 'one_click' actions "
            "carry a committed script the control plane can run.",
        )

    ticket = session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
    if not ticket:
        raise HTTPException(400, "Approval is not attached to a ticket")
    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        raise HTTPException(400, "Ticket has no workspace")
    if not (approval.stage_key or ticket.workflow_stage_key):
        # Checked before the script runs: success lifts the block by requeueing
        # a stage, and with none to requeue the run would answer nothing.
        raise HTTPException(400, "Neither the card nor its ticket names a stage to requeue")
    return approval, action, ticket, workspace


@router.post("/approvals/{approval_id}/run")
def run_human_action(
    approval_id: str,
    session: Session = Depends(get_session),
) -> dict:
    """Run a one-click prepared action, capture what it said, and clear the block.

    This is the half of lg-workflow-integrity-460 that stops a result being
    *transcribed*: the person says go, the script runs, its output lands on the
    ticket as evidence, and the block lifts without a separate requeue. A person
    reading numbers off a screen and retyping them was most of the work the
    original handover created.

    Only ONE_CLICK actions run, and only via their committed `script_path` —
    never the `command` string, which an agent wrote.
    """
    approval, action, ticket, workspace = _runnable_human_action(session, approval_id)

    # The ticket's own tree: the agent that prepared the script ran there, and its
    # work stays on the ticket's branch, so the primary checkout never has it.
    ticket_root = resolve_ticket_root(session, ticket, workspace)
    result = run_prepared_action(repo_path=str(ticket_root), action=action)
    callbacks = OrchestrationCallbackService(session)
    callbacks.attach_artifact(
        ticket,
        kind=ArtifactKind.CONTEXT if result.ok else "error",
        title=f"Human action — {action.command or action.script_path}",
        content={
            "message": result.output or result.error,
            "run_code": "",
            "agent_id": "",
            "stage_key": approval.stage_key,
            "command": action.command or action.script_path,
        },
        evidence_kind=PREPARED_ACTION_EVIDENCE_KIND if result.ok else "",
    )
    if not result.ok:
        # The block stays. A failed capture has not answered the question, and
        # clearing it here would report success the run never had.
        return {
            "ok": False,
            "exit_code": result.exit_code,
            "error": result.error,
            "ticket_state": ticket.state.value,
        }

    # Resolving the card is this route's; lifting the block is a requeue, the
    # same one an operator makes, so its reason is recorded and the state is
    # not pinned. The requeue commits the card's approval with it.
    approval_state.transition(approval, ApprovalStatus.APPROVED, caller="inbox.run_human_action")
    session.add(approval)
    run_rest_operation(
        session,
        OperationId.TICKET_REQUEUE,
        {
            "ticket_id": ticket.id,
            "stage_key": approval.stage_key,
            "reason": f"Human action ran: {action.command or action.script_path} "
            f"(inbox card {approval.id})",
            "state": TicketState.IN_PROGRESS,
        },
    )
    guard_resolved_approval(session, approval)
    return {
        "ok": True,
        "exit_code": result.exit_code,
        "output": result.output,
        "ticket_state": ticket.state.value,
    }
