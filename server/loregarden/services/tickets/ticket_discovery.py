"""Ticket discovery helpers for MCP tools and agent run context."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.services.sql_like import LikePattern, like_contains
from loregarden.services.tickets.ticket_ids import resolve as resolve_external_id
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlalchemy import ColumnElement
from sqlmodel import Session, col, select

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def looks_like_ticket_uuid(value: str) -> bool:
    text = value.strip()
    if not _UUID_RE.match(text):
        return False
    try:
        UUID(text)
    except ValueError:
        # silent-ok: a rejected parse is this predicate's False answer, not a failure
        return False
    return True


def _workspace_by_slug(session: Session, workspace_slug: str) -> Workspace | None:
    return session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()


def compact_ticket_row(session: Session, ticket: Ticket) -> dict[str, Any]:
    ws = workspace_for_ticket(session, ticket)
    return {
        "id": ticket.id,
        "external_id": ticket.external_id,
        # Included so an agent handed a pre-restructure id in an older artifact or
        # branch name can see which ticket it now names, rather than concluding the
        # ticket is gone.
        "legacy_external_id": ticket.legacy_external_id,
        "title": ticket.title,
        "state": ticket.state.value if hasattr(ticket.state, "value") else str(ticket.state),
        "work_item_type": ticket.work_item_type.value
        if hasattr(ticket.work_item_type, "value")
        else str(ticket.work_item_type),
        "workspace_slug": ws.slug if ws else "",
        "workflow_stage_key": ticket.workflow_stage_key,
        "workflow_stage_status": ticket.workflow_stage_status.value
        if hasattr(ticket.workflow_stage_status, "value")
        else str(ticket.workflow_stage_status),
        "parent_ticket_id": ticket.parent_ticket_id or "",
        "priority": ticket.priority,
    }


def _scoped_ticket_query(
    session: Session, item_type: WorkItemType | None, workspace_slug: str
) -> tuple[Any, str | None] | None:
    """The base ticket query and the workspace it is scoped to.

    None when the named workspace does not exist, which lists nothing.
    """
    if item_type == WorkItemType.INITIATIVE:
        # Initiatives bind to no workspace, so a workspace filter could only ever
        # answer "none" — list them globally and ignore the slug.
        return select(Ticket), None
    if not workspace_slug:
        raise ValueError("workspace_slug is required unless work_item_type is 'initiative'")
    ws = _workspace_by_slug(session, workspace_slug)
    if not ws:
        return None
    return select(Ticket).where(Ticket.workspace_id == ws.id), ws.id


def list_tickets_mcp(
    session: Session,
    *,
    workspace_slug: str = "",
    state: str | None = None,
    work_item_type: str | None = None,
    search: str | None = None,
    parent_ticket_id: str | None = None,
    parent_external_id: str | None = None,
    roots_only: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    item_type = WorkItemType(work_item_type) if work_item_type else None
    scoped = _scoped_ticket_query(session, item_type, workspace_slug)
    if scoped is None:
        return {"workspace_slug": workspace_slug, "count": 0, "tickets": []}
    query, workspace_id = scoped

    if state:
        query = query.where(Ticket.state == TicketState(state))
    if item_type:
        query = query.where(Ticket.work_item_type == item_type)
    if parent_ticket_id:
        query = query.where(Ticket.parent_ticket_id == parent_ticket_id)
    if parent_external_id:
        parent = resolve_external_id(session, parent_external_id, workspace_id=workspace_id)
        if not parent:
            return {"workspace_slug": workspace_slug, "count": 0, "tickets": []}
        query = query.where(Ticket.parent_ticket_id == parent.id)
    if roots_only:
        query = query.where(col(Ticket.parent_ticket_id).is_(None))
    if search:
        term = like_contains(search.strip())
        query = query.where(
            title_or_id_matches(term)
            # Someone searching a ticket they knew under its old id should find it.
            # `legacy_external_id` is underscore-dense, so the escape matters on
            # the data side here as much as on the needle.
            | col(Ticket.legacy_external_id).like(term.pattern, escape=term.escape)
        )

    cap = max(1, min(limit, 100))
    tickets = session.exec(query.order_by(Ticket.priority, Ticket.created_at).limit(cap)).all()
    rows = [compact_ticket_row(session, ticket) for ticket in tickets]
    return {"workspace_slug": workspace_slug, "count": len(rows), "tickets": rows}


def _neighbor_row(ticket: Ticket) -> dict[str, Any]:
    """A sibling or child, as much as an agent needs to tell them apart.

    Neighbors share a parent and a workspace, which `self` and `parent` already
    carry in full; repeating them, the uuid and the legacy id on every row made
    the neighbor lists most of a read (31 KB of a 48 KB brief for a milestone
    with 69 children). The external id resolves in every tool.
    """
    return {
        "external_id": ticket.external_id,
        "title": ticket.title,
        "state": ticket.state.value,
        "work_item_type": ticket.work_item_type.value,
        "workflow_stage_key": ticket.workflow_stage_key,
        "workflow_stage_status": ticket.workflow_stage_status.value,
    }


def ticket_neighbors_mcp(session: Session, ticket: Ticket) -> dict[str, Any]:
    """Parent, siblings, and direct children for the active ticket."""
    parent = None
    siblings: list[dict[str, Any]] = []
    if ticket.parent_ticket_id:
        parent_ticket = session.get(Ticket, ticket.parent_ticket_id)
        if parent_ticket:
            parent = compact_ticket_row(session, parent_ticket)
            siblings = [
                _neighbor_row(sibling)
                for sibling in session.exec(
                    select(Ticket).where(
                        Ticket.parent_ticket_id == parent_ticket.id,
                        Ticket.id != ticket.id,
                    )
                ).all()
            ]

    children = [
        _neighbor_row(child)
        for child in session.exec(
            select(Ticket).where(Ticket.parent_ticket_id == ticket.id).order_by(Ticket.priority)
        ).all()
    ]

    return {
        "self": compact_ticket_row(session, ticket),
        "parent": parent,
        "siblings": siblings,
        "children": children,
    }


def title_or_id_matches(term: LikePattern) -> ColumnElement[bool]:
    """A ticket whose title or external id contains `term`: what a ticket search reads.

    One clause for the board's search and the agent's, so the two cannot drift
    into matching different tickets for the same words.
    """
    return col(Ticket.title).like(term.pattern, escape=term.escape) | col(Ticket.external_id).like(
        term.pattern, escape=term.escape
    )
