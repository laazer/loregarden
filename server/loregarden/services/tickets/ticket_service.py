"""Create and manage work items (tickets)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from typing import Unpack

from loregarden.core.event_bus import event_bus
from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.models.domain import (
    WORKFLOW_WORK_ITEM_TYPES,
    EventType,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.acceptance_criteria import guard_criteria_growth, serialize_criteria
from loregarden.services.hierarchy_service import child_count, validate_parent_assignment
from loregarden.services.initiative_coverage import initiatives_tracking
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.piece_model import PieceFields, resolve_new_piece
from loregarden.services.tickets.ticket_dependencies import (
    LazyWaitGraph,
    TicketDependencyService,
    refuse_prerequisites_for_new_child,
)
from loregarden.services.tickets.ticket_growth_guard import guard_description_growth
from loregarden.services.tickets.ticket_ids import assign_external_id, assign_initiative_external_id
from loregarden.services.tickets.ticket_rollup import reconcile_lineage
from loregarden.services.tickets.ticket_rows import purge_ticket_rows
from loregarden.services.tickets.ticket_workspace_binding import validate_workspace_binding
from loregarden.services.workflow_service import resolve_workspace_stages
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, col, select

_create_ticket_lock = threading.Lock()


class TicketService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create_ticket(
        self,
        *,
        workspace_slug: str | None = None,
        title: str,
        work_item_type: WorkItemType,
        parent_ticket_id: str | None = None,
        description: str = "",
        acceptance_criteria: list[str] | None = None,
        priority: int = 3,
        milestone: str = "",
        external_id: str = "",
        is_integration_review: bool = False,
        depends_on: Sequence[Ticket] = (),
        created_by: str = "user",
        on_insert: Callable[[Ticket], object] | None = None,
        **piece_fields: Unpack[PieceFields],
    ) -> Ticket:
        """Create a ticket, and with ``depends_on`` the prerequisites it waits for.

        ``piece_fields`` are the work-model fields (kind, conceptual, estimate,
        risk, integration point, theme); see `piece_model`. A refusal writes nothing.

        ``on_insert`` adds rows that must exist exactly when the ticket does
        (a finding's discovery row): it runs before the ticket's first commit.

        The edges are written before the ticket can be seen by any dispatcher,
        so a ticket filed as waiting on unfinished work is never picked up
        before it says so. lg-milestone-that-1315 was filed with "blocked on
        1314" only in its prose, and spent five agent turns finding that out.
        """
        with _create_ticket_lock:
            return self._create_ticket_impl(
                workspace_slug=workspace_slug,
                title=title,
                work_item_type=work_item_type,
                parent_ticket_id=parent_ticket_id,
                description=description,
                acceptance_criteria=acceptance_criteria,
                priority=priority,
                milestone=milestone,
                external_id=external_id,
                is_integration_review=is_integration_review,
                depends_on=depends_on,
                created_by=created_by,
                on_insert=on_insert,
                **piece_fields,
            )

    def _validated_parent(
        self,
        *,
        workspace_id: str | None,
        work_item_type: WorkItemType,
        parent_ticket_id: str | None,
    ) -> Ticket | None:
        """The parent this work item may hang off, or None for a parentless root."""
        if not parent_ticket_id:
            validate_parent_assignment(work_item_type, None)
            return None

        parent = self.session.get(Ticket, parent_ticket_id)
        if not parent:
            raise ValueError("Parent work item not found in workspace")
        # Null-workspace INITIATIVE parents may own a workspace-bound child.
        if parent.workspace_id is not None and parent.workspace_id != workspace_id:
            raise ValueError("Parent work item not found in workspace")
        validate_parent_assignment(work_item_type, parent.work_item_type)
        return parent

    def _reject_taken_supplied_id(
        self, *, workspace_id: str | None, ticket: Ticket, supplied_id: str
    ) -> None:
        """Refuse a caller-supplied id that some other ticket already answers to.

        Checked against both spellings. A supplied id that shadows another
        ticket's own id is worse than a plain duplicate: resolution matches
        `external_id` first, so the new ticket would never answer to the id it was
        created under, and nothing would say why.

        Excluding this ticket is not belt-and-braces: deriving a milestone's code
        adds it to the session, so the query below autoflushes it and would
        otherwise find the new ticket as its own duplicate.
        """
        if not supplied_id:
            return
        dup = self.session.exec(
            select(Ticket).where(
                Ticket.workspace_id == workspace_id,
                (col(Ticket.external_id) == supplied_id)
                | (col(Ticket.legacy_external_id) == supplied_id),
                Ticket.id != ticket.id,
            )
        ).first()
        if dup:
            raise ValueError(f"external_id already exists: {supplied_id}")

    def _resolve_create_workspace(
        self,
        *,
        workspace_slug: str | None,
        work_item_type: WorkItemType,
    ) -> tuple[Workspace | None, str | None]:
        """Resolve workspace for create, enforcing the binding seam first."""
        slug = (workspace_slug or "").strip()
        if work_item_type == WorkItemType.INITIATIVE:
            # Binding before lookup so a non-empty slug cannot false-green as
            # "Workspace not found" (AC1) and a missing slug cannot false-green
            # as "Workspace not found: None" (AC2 adversarial pin).
            if slug:
                validate_workspace_binding(work_item_type, slug)
            validate_workspace_binding(work_item_type, None)
            return None, None

        if not slug:
            validate_workspace_binding(work_item_type, None)
        ws = self.session.exec(select(Workspace).where(Workspace.slug == slug)).first()
        if not ws:
            raise UnknownWorkspaceSlug(workspace_slug)
        validate_workspace_binding(work_item_type, ws.id)
        return ws, ws.id

    def _assign_create_identity(
        self,
        ticket: Ticket,
        *,
        ws: Workspace | None,
        work_item_type: WorkItemType,
        external_id: str,
        workspace_slug: str | None,
    ) -> tuple:
        """Spell external_id / workflow stage fields for a new ticket."""
        if work_item_type == WorkItemType.INITIATIVE:
            # Global init-* spelling; never workspace assign_external_id / workflow.
            assign_initiative_external_id(self.session, ticket, supplied_id=external_id.strip())
            return None, None

        if ws is None:
            raise UnknownWorkspaceSlug(workspace_slug)
        supplied_id = external_id.strip().lower()
        self._reject_taken_supplied_id(workspace_id=ws.id, ticket=ticket, supplied_id=supplied_id)
        assign_external_id(self.session, ticket, ws, supplied_id=supplied_id)

        template, stages = resolve_workspace_stages(self.session, ws)
        if work_item_type in WORKFLOW_WORK_ITEM_TYPES:
            if not template or not stages:
                raise ValueError("Workspace has no workflow template for executable work items")
            first_stage = min(stages, key=lambda s: s.order)
            ticket.workflow_stage_key = first_stage.key
            ticket.workflow_stage_status = StageStatus.PENDING
        return template, stages

    def _create_ticket_impl(
        self,
        *,
        workspace_slug: str | None = None,
        title: str,
        work_item_type: WorkItemType,
        parent_ticket_id: str | None = None,
        description: str = "",
        acceptance_criteria: list[str] | None = None,
        priority: int = 3,
        milestone: str = "",
        external_id: str = "",
        is_integration_review: bool = False,
        depends_on: Sequence[Ticket] = (),
        created_by: str = "user",
        on_insert: Callable[[Ticket], object] | None = None,
        **piece_fields: Unpack[PieceFields],
    ) -> Ticket:
        title = title.strip()
        if not title:
            raise ValueError("Title is required")
        piece = resolve_new_piece(work_item_type, piece_fields)

        if priority < 1 or priority > 3:
            raise ValueError("Priority must be between 1 and 3")
        guard_criteria_growth([], acceptance_criteria)
        guard_description_growth(None, description)

        ws, workspace_id = self._resolve_create_workspace(
            workspace_slug=workspace_slug,
            work_item_type=work_item_type,
        )

        parent = self._validated_parent(
            workspace_id=workspace_id,
            work_item_type=work_item_type,
            parent_ticket_id=parent_ticket_id,
        )

        inherited_milestone = milestone.strip() or (parent.milestone if parent else "")

        ticket = Ticket(
            external_id="",
            workspace_id=workspace_id,
            title=title,
            description=description.strip(),
            state=TicketState.BACKLOG,
            priority=priority,
            milestone=inherited_milestone,
            work_item_type=work_item_type,
            parent_ticket_id=parent_ticket_id,
            acceptance_criteria_json=serialize_criteria(acceptance_criteria),
            is_integration_review=is_integration_review,
            last_updated_by=created_by,
            **piece,
        )

        template, stages = self._assign_create_identity(
            ticket,
            ws=ws,
            work_item_type=work_item_type,
            external_id=external_id,
            workspace_slug=workspace_slug,
        )

        # One wait graph for the whole create: the refusal below asks it once per
        # prerequisite and the writer below asks it again per edge, which was two
        # whole-database reads per prerequisite (lg-carry-product-3348 C11).
        waits = LazyWaitGraph(self.session)
        # Every refusal before the first commit, so a refused create leaves nothing.
        refuse_prerequisites_for_new_child(self.session, parent_ticket_id, depends_on, waits=waits)
        self.session.add(ticket)
        if on_insert is not None:
            try:
                self.session.flush()
                on_insert(ticket)
            except Exception:
                # Neither row is written: the caller's commit must not carry a half.
                self.session.rollback()
                raise
        ticket_id = ticket.id
        self.session.commit()
        ticket = self.session.get(Ticket, ticket_id) or ticket

        # A new ticket has no dependents yet, so no edge from it can close a cycle.
        # The graph is the one `refuse_prerequisites_for_new_child` already asked,
        # and it deliberately predates this row: the only loop an edge from a new
        # ticket can close runs through its ancestors, and that is the stricter,
        # earlier form of the same two checks, asked above before anything was
        # written. Re-reading the database here would answer the same question a
        # second time per prerequisite.
        dependencies = TicketDependencyService(self.session)
        for prerequisite in depends_on:
            dependencies.add_dependency(
                ticket.id, prerequisite.id, created_by=created_by, graph=waits.graph()
            )

        if work_item_type in WORKFLOW_WORK_ITEM_TYPES and template and stages:
            instance = WorkflowInstance(
                ticket_id=ticket.id,
                template_id=template.id,
                template_version=template.version,
                current_stage_key=ticket.workflow_stage_key,
                stages_json=initial_stages_json(stages),
            )
            self.session.add(instance)
            self.session.commit()
            OrchestrationService(self.session).reconcile_ticket(ticket)

        event_bus.publish(
            self.session,
            EventType.TICKET_CREATED,
            workspace_id=workspace_id,
            ticket_id=ticket.id,
            payload={
                "external_id": ticket.external_id,
                "work_item_type": work_item_type.value,
            },
        )
        ticket.updated_at = utcnow()
        self.session.add(ticket)
        ticket_id = ticket.id
        self.session.commit()
        return self.session.get(Ticket, ticket_id) or ticket

    def delete_ticket(self, ticket_id: str) -> None:
        ticket = self.session.get(Ticket, ticket_id)
        if not ticket:
            raise ValueError("Ticket not found")
        if child_count(self.session, ticket_id) > 0:
            raise ValueError("Delete or reassign child work items before deleting this ticket")

        parent_id = ticket.parent_ticket_id
        tracking = initiatives_tracking(self.session, [ticket_id])
        # Every row naming the ticket, by the schema's own foreign keys: a hand
        # list of owned tables went stale with each new table (friction
        # evidence, path claims, criteria) and the delete was refused.
        purge_ticket_rows(self.session, [ticket_id])
        # Losing an open child can finish its parent (an initiative whose last
        # unfinished milestone was deleted is done) — and so can losing a member.
        reconcile_lineage(self.session, parent_id)
        for initiative_id in tracking:
            reconcile_lineage(self.session, initiative_id)
