"""HTTP surface for a chat's ticket plan: the `ticket_plan` card reads, edits and creates it.

Each route runs its operation (`services/operations/ticket_plan_operations.py`).
A plan that is not there is a 404; one already created or replaced, or one whose
commit is already running, is a 409; a draft with problems is a 422 listing
every one of them.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from loregarden.api.operation_inputs import OperationBody
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.models.domain import TicketStudioCommitResult
from loregarden.services.operations import OperationId
from loregarden.services.tickets.ticket_plans import TicketPlanView
from sqlmodel import Session

router = APIRouter(prefix="/api/ticket-plans", tags=["ticket-plans"])

_DB = Depends(get_session)


class TicketPlanDraftEdit(
    OperationBody, operation=OperationId.TICKET_PLAN_DRAFT_UPDATE, supplied={"plan_id"}
):
    """The whole draft as the operator left it, selection included."""


@router.get("/{plan_id}", response_model=TicketPlanView)
def read_ticket_plan(plan_id: str, session: Session = _DB) -> TicketPlanView:
    return run_rest_operation(session, OperationId.TICKET_PLAN_READ, {"plan_id": plan_id})


@router.patch("/{plan_id}/draft", response_model=TicketPlanView)
def edit_ticket_plan_draft(
    plan_id: str, body: TicketPlanDraftEdit, session: Session = _DB
) -> TicketPlanView:
    return run_rest_operation(
        session,
        OperationId.TICKET_PLAN_DRAFT_UPDATE,
        {**body.model_dump(), "plan_id": plan_id},
    )


@router.post("/{plan_id}/commit", response_model=TicketStudioCommitResult)
def commit_ticket_plan(plan_id: str, session: Session = _DB) -> TicketStudioCommitResult:
    return run_rest_operation(session, OperationId.TICKET_PLAN_COMMIT, {"plan_id": plan_id})
