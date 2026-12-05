"""Create and manage work items (tickets)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from typing import Unpack

from loregarden.core.event_bus import event_bus
from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.models.domain import (
    WORKFLOW_WORK_ITEM_TYPES,
    AgentRun,
    Approval,
    Artifact,
    AutoFixAttempt,
    BtwExchange,
    CIRunResult,
    DomainEvent,
    EventType,
    GithubIssueLink,
    InitiativeMember,
    OrchestrationRun,
    QueuedRun,
    RunMessage,
    RunOutputReview,
    StageFanoutAttempt,
    StageFanoutGroup,
    StageStatus,
    Ticket,
    TicketDependency,
    TicketDiffComment,
    TicketRelation,
    TicketState,
    TicketStudioSession,
    TriageMessage,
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
from loregarden.services.ticket_dependencies import (
    TicketDependencyService,
    refuse_prerequisites_for_new_child,
)
from loregarden.services.ticket_growth_guard import guard_description_growth
from loregarden.services.ticket_ids import assign_external_id, assign_initiative_external_id
from loregarden.services.ticket_rollup import reconcile_lineage
from loregarden.services.ticket_workspace_binding import validate_workspace_binding
from loregarden.services.workflow_service import resolve_workspace_stages
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, col, select

# Tables owning a direct `ticket_id` column, deleted (in this order) when a
# ticket is removed. The order is a dependency order — a table that references
# another in this tuple comes first — and `delete_ticket` flushes between them
# so the emitted DELETEs keep it. Anything referencing a ticket and missing here
# outlives the ticket as an orphan row.
_TICKET_OWNED_TABLES = (
    GithubIssueLink,
    InitiativeMember,
    QueuedRun,
    TicketDiffComment,
    DomainEvent,
    TriageMessage,
    Approval,
    RunMessage,
    BtwExchange,
    TicketDependency,
    TicketRelation,
    StageFanoutGroup,
    Artifact,
    AgentRun,
    OrchestrationRun,
    CIRunResult,
    WorkflowInstance,
)

# Edges pointing at a ticket from a column that is not named `ticket_id`. The
# `_TICKET_OWNED_TABLES` sweep matches on `ticket_id` alone, so an inbound edge
# — another ticket depending on this one — is invisible to it.
_TICKET_INBOUND_EDGES = (
    (TicketDependency, TicketDependency.depends_on_ticket_id),
    (TicketRelation, TicketRelation.related_ticket_id),
    # An initiative's members; deleting it stops tracking them, nothing more.
    (InitiativeMember, InitiativeMember.initiative_id),
)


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

        # Every refusal before the first commit, so a refused create leaves nothing.
        refuse_prerequisites_for_new_child(self.session, parent_ticket_id, depends_on)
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
        dependencies = TicketDependencyService(self.session)
        for prerequisite in depends_on:
            dependencies.add_dependency(ticket.id, prerequisite.id, created_by=created_by)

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

    def _delete_grandchildren(self, ticket_id: str) -> None:
        """Rows reaching the ticket through one of its children, not directly.

        They carry no `ticket_id` of their own, so the `_TICKET_OWNED_TABLES`
        sweep cannot see them — and each would outlive the child it hangs off.
        """
        agent_run_ids = self.session.exec(
            select(AgentRun.id).where(AgentRun.ticket_id == ticket_id)
        ).all()
        for review in self.session.exec(
            select(RunOutputReview).where(col(RunOutputReview.run_id).in_(agent_run_ids))
        ).all():
            self.session.delete(review)

        ci_run_result_ids = self.session.exec(
            select(CIRunResult.id).where(CIRunResult.ticket_id == ticket_id)
        ).all()
        for attempt in self.session.exec(
            select(AutoFixAttempt).where(
                col(AutoFixAttempt.ci_run_result_id).in_(ci_run_result_ids)
            )
        ).all():
            self.session.delete(attempt)

        fanout_group_ids = self.session.exec(
            select(StageFanoutGroup.id).where(StageFanoutGroup.ticket_id == ticket_id)
        ).all()
        for attempt in self.session.exec(
            select(StageFanoutAttempt).where(col(StageFanoutAttempt.group_id).in_(fanout_group_ids))
        ).all():
            self.session.delete(attempt)

    def _delete_owned_rows(self, ticket_id: str) -> None:
        """Every row that names this ticket, in an order SQLite would accept."""
        for studio_session in self.session.exec(
            select(TicketStudioSession).where(TicketStudioSession.parent_ticket_id == ticket_id)
        ).all():
            # Kept, not deleted: a studio session outlives the ticket it drafted.
            studio_session.parent_ticket_id = None
            self.session.add(studio_session)

        for model, column in _TICKET_INBOUND_EDGES:
            for row in self.session.exec(select(model).where(column == ticket_id)).all():
                self.session.delete(row)

        # Flush per table rather than once at the end: within a single flush the
        # unit of work orders statements by mapper dependency, and these tables
        # are joined by raw foreign keys with no ORM relationship to derive that
        # order from — it emitted `DELETE FROM tickets` ahead of the child rows.
        for model in _TICKET_OWNED_TABLES:
            for row in self.session.exec(select(model).where(model.ticket_id == ticket_id)).all():
                self.session.delete(row)
            self.session.flush()

    def delete_ticket(self, ticket_id: str) -> None:
        ticket = self.session.get(Ticket, ticket_id)
        if not ticket:
            raise ValueError("Ticket not found")
        if child_count(self.session, ticket_id) > 0:
            raise ValueError("Delete or reassign child work items before deleting this ticket")

        parent_id = ticket.parent_ticket_id
        tracking = initiatives_tracking(self.session, [ticket_id])
        self._delete_grandchildren(ticket_id)
        self._delete_owned_rows(ticket_id)
        self.session.delete(ticket)
        self.session.commit()
        # Losing an open child can finish its parent (an initiative whose last
        # unfinished milestone was deleted is done) — and so can losing a member.
        reconcile_lineage(self.session, parent_id)
        for initiative_id in tracking:
            reconcile_lineage(self.session, initiative_id)
