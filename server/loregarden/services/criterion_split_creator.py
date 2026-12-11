"""The ticket creator behind `criterion_split`, installed on import.

It lives up here because `TicketService` imports the orchestration modules
that call `criterion_split` (see `operation_split`, the same wiring).
"""

from __future__ import annotations

from loregarden.db.started_brick_children_guard import scope_control_refinement
from loregarden.models.domain import Ticket, WorkItemType
from loregarden.services.criterion_split import SPLIT_BY, set_split_ticket_creator
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlmodel import Session


def _create_split_ticket(
    session: Session,
    source: Ticket,
    parent_id: str,
    item_type: WorkItemType,
    title: str,
    description: str,
    criteria: list[str],
) -> Ticket:
    workspace = workspace_for_ticket(session, source)
    # Scope control (§4.1): the gatekeeper splits a criterion off a ticket whose
    # stages have already run, which `started_brick_children_guard` otherwise
    # refuses — and its refusal names this path as where mid-run work goes.
    with scope_control_refinement(parent_id):
        return TicketService(session).create_ticket(
            workspace_slug=workspace.slug if workspace else None,
            title=title,
            work_item_type=item_type,
            parent_ticket_id=parent_id,
            description=description,
            acceptance_criteria=criteria,
            priority=source.priority,
            created_by=SPLIT_BY,
        )


set_split_ticket_creator(_create_split_ticket)
