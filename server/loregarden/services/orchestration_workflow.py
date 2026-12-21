"""A ticket's workflow instance: resolving its stages, creating and reconciling it, reading it.

The base of `OrchestrationService`, which composes it with the stage lifecycle
(`orchestration_stage_lifecycle`) and run start (`orchestration_run_start`).
Everything else on the service reaches the instance through these methods.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import cast

from loregarden.models.domain import (
    WORKFLOW_WORK_ITEM_TYPES,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowStageView,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.tickets.ticket_rollup import (
    has_children,
    reconcile_ancestors,
    reconcile_parent,
)
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_service import (
    UNREAD_INSTANCE,
    InstanceOrUnread,
    resolve_ticket_stages,
    resolve_ticket_transitions,
    resolve_workspace_stages,
    workflow_instance_for,
)
from loregarden.services.workflow_state import (
    build_stage_views,
    derive_workflow,
    initial_stages_json,
    next_executable_stage,
    parse_stage_map,
    reconcile_workflow_state,
    stage_views_readonly,
)
from sqlmodel import Session, select


class WorkflowInstanceMixin:
    """Find, create, reconcile and read a ticket's workflow instance."""

    session: Session

    def get_workspace(self, slug: str) -> Workspace | None:
        return self.session.exec(select(Workspace).where(Workspace.slug == slug)).first()

    def get_ticket(self, ticket_id: str) -> Ticket | None:
        return self.session.get(Ticket, ticket_id)

    def get_template_for_ticket(self, ticket: Ticket) -> WorkflowTemplate | None:
        template, _ = resolve_ticket_stages(self.session, ticket)
        return template

    def get_workflow_instance(self, ticket_id: str) -> WorkflowInstance | None:
        return workflow_instance_for(self.session, ticket_id)

    def _resolve_stages(
        self, ticket: Ticket, *, instance: InstanceOrUnread = UNREAD_INSTANCE
    ) -> tuple[WorkflowInstance | None, list]:
        """This ticket's instance and stages.

        ``instance`` is the row a caller already holds: `reconcile_ticket` is
        handed one by `ensure_workflow_instance` and used to read it twice more
        here (lg-carry-product-3348). ``None`` is a real answer, so the default is
        the sentinel.
        """
        resolved = (
            self.get_workflow_instance(ticket.id)
            if instance is UNREAD_INSTANCE
            else cast("WorkflowInstance | None", instance)
        )
        _, stages = resolve_ticket_stages(self.session, ticket, instance=resolved)
        return resolved, stages

    def next_executable_stage_key(self, ticket: Ticket) -> str | None:
        """The stage a driver should run next, or None if nothing may run.

        Public because every driver needs it, not just the builtin one: an
        external harness asking for its next stage has no other way to resolve
        the ticket's stage map. See ``next_executable_stage`` for the rules.
        """
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            return None
        return next_executable_stage(stages, parse_stage_map(instance, stages))

    def stage_definition(self, ticket: Ticket, stage_key: str) -> WorkflowStageDef | None:
        """This ticket's definition of ``stage_key``, or None if it has none.

        Public for the same reason as ``next_executable_stage_key``: a driver
        outside this process has to know what kind of stage it is being handed
        before it can run it (see ``services.parallel_stage``).
        """
        _, stages = self._resolve_stages(ticket)
        return next((s for s in stages if s.key == stage_key), None) if stages else None

    def stage_status(self, ticket: Ticket, stage_key: str) -> StageStatus | None:
        """The recorded status of ``stage_key`` on this ticket's instance."""
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            return None
        return parse_stage_map(instance, stages).get(stage_key)

    def _resolve_transitions(self, ticket: Ticket) -> list[dict[str, str]]:
        return resolve_ticket_transitions(self.session, ticket)

    def ensure_workflow_instance(
        self, ticket: Ticket, *, commit: bool = True
    ) -> tuple[WorkflowInstance | None, bool]:
        """Attach a workflow instance to feature/task/bug tickets when missing."""
        if ticket.work_item_type not in WORKFLOW_WORK_ITEM_TYPES:
            return self.get_workflow_instance(ticket.id), False
        if ticket.workflow_disabled:
            return None, False

        ws = workspace_for_ticket(self.session, ticket)
        if not ws:
            return None, False
        existing = self.get_workflow_instance(ticket.id)
        template, stages = resolve_ticket_stages(self.session, ticket, instance=existing)
        if not template or not stages:
            template, stages = resolve_workspace_stages(self.session, ws)
        if not template or not stages:
            return None, False

        instance, changed = self._attach_instance(ticket, template, stages, existing=existing)
        if changed:
            self._reconcile_workflow(ticket, instance, stages)
            self.session.add(ticket)
            self.session.add(instance)
            if commit:
                self.session.commit()
        return instance, changed

    def _attach_instance(
        self,
        ticket: Ticket,
        template: WorkflowTemplate,
        stages: list[WorkflowStageDef],
        *,
        existing: InstanceOrUnread = UNREAD_INSTANCE,
    ) -> tuple[WorkflowInstance, bool]:
        """The ticket's instance on ``template``, created or re-templated; True if it changed.

        ``existing`` is the row its caller already read; ``None`` means it has none.
        """
        instance = (
            self.get_workflow_instance(ticket.id)
            if existing is UNREAD_INSTANCE
            else cast("WorkflowInstance | None", existing)
        )
        if not instance:
            if not ticket.workflow_stage_key:
                first_stage = min(stages, key=lambda s: s.order)
                ticket.workflow_stage_key = first_stage.key
                ticket.workflow_stage_status = StageStatus.PENDING
            instance = WorkflowInstance(
                ticket_id=ticket.id,
                template_id=template.id,
                template_version=template.version,
                current_stage_key=ticket.workflow_stage_key,
                stages_json=initial_stages_json(stages),
            )
            self.session.add(instance)
            return instance, True
        if instance.template_id != template.id:
            instance.template_id = template.id
            instance.template_version = template.version
            return instance, True
        return instance, False

    def _owns_state(self, ticket: Ticket) -> bool:
        """Whether this ticket's own workflow may write its state.

        A parent's state belongs to `ticket_rollup`, which reads its children.
        The workflow answer for a parent is `backlog` in perpetuity — nothing
        runs a parent's stages, so they never leave `triage/pending` — and it
        used to overwrite the rollup on any read.
        """
        return not has_children(self.session, ticket.id)

    def _reconcile_workflow(
        self,
        ticket: Ticket,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        *,
        owns_state: bool | None = None,
    ) -> dict[str, StageStatus]:
        """Every workflow reconcile in this service, with the owner decided once.

        A seam rather than a keyword at each call site: the rule is easy to
        state and was previously enforced nowhere, so a new call site should
        inherit it instead of remembering it.

        ``owns_state`` is that decision when the caller has already made it:
        `reconcile_ticket` asks the same children read twice otherwise, once here
        and once to decide whether to roll the parent up (lg-carry-product-3348).
        """
        if owns_state is None:
            owns_state = self._owns_state(ticket)
        return reconcile_workflow_state(
            ticket, instance, stages, persist=False, owns_state=owns_state
        )

    def reconcile_ticket(self, ticket: Ticket, *, commit: bool = True) -> Ticket:
        instance, ensured = self.ensure_workflow_instance(ticket, commit=False)
        _, stages = self._resolve_stages(ticket, instance=instance)
        if not instance or not stages:
            if commit and ensured:
                self.session.commit()
            return ticket
        before = (
            ticket.state,
            ticket.workflow_stage_key,
            ticket.workflow_stage_status,
            instance.stages_json,
        )
        owns_state = self._owns_state(ticket)
        self._reconcile_workflow(ticket, instance, stages, owns_state=owns_state)
        # A read repairs a parent rather than merely declining to corrupt it.
        # The push-on-child-change hook and the startup sweep both leave windows
        # — a child created rather than moved, a server that has not restarted —
        # and this is the call every ticket read already passes through.
        if not owns_state:
            reconcile_parent(self.session, ticket)
        after = (
            ticket.state,
            ticket.workflow_stage_key,
            ticket.workflow_stage_status,
            instance.stages_json,
        )
        if commit and (before != after or ensured):
            self.session.add(ticket)
            self.session.add(instance)
            self.session.commit()
            if before[0] != after[0]:
                # This ticket's state moved, so every parent above it is now a
                # summary of something that changed. Hooked here because this is
                # the widest point an orchestrated state change passes through;
                # the startup sweep covers whatever still slips past it.
                reconcile_ancestors(self.session, ticket)
        return ticket

    def _instance_for_read(
        self, ticket: Ticket, stages: list[WorkflowStageDef]
    ) -> WorkflowInstance:
        """This ticket's workflow instance, or a transient stand-in for one.

        8 of the 13 seeded tickets have no instance — every one a milestone,
        feature or capability. The old read path *created* one here, which is
        the write this ticket removes; returning nothing instead would blank the
        board for those rows.

        So a stand-in is built and never added to the session: a reader sees the
        stages the ticket would have, and the database is not touched. Whatever
        legitimately starts work on the ticket creates the real one
        (lg-workflow-integrity-606).
        """
        instance = self.get_workflow_instance(ticket.id)
        if instance is not None:
            return instance
        return WorkflowInstance(
            ticket_id=ticket.id,
            template_id="",
            template_version=0,
            current_stage_key=(
                ticket.workflow_stage_key or min(stages, key=lambda st: st.order).key
            ),
            stages_json=initial_stages_json(stages),
        )

    def stage_views_for_read(self, ticket: Ticket) -> list[WorkflowStageView]:
        """Stage views for a serializer: no instance created, nothing committed.

        `build_stage_views` below ensures an instance and commits twice, and
        `GET /api/tickets` called it once per row — 21 commits for 13 tickets,
        measured — while creating workflow instances as a side effect of a read.
        A ticket with no instance yet returns no stages here rather than being
        given one (lg-workflow-integrity-606).
        """
        _, stages = self._resolve_stages(ticket)
        if not stages:
            return []
        return stage_views_readonly(ticket, self._instance_for_read(ticket, stages), stages)

    def stage_cursor_for_read(self, ticket: Ticket) -> tuple[str, StageStatus]:
        """The stage key and status this ticket's workflow derives, without
        writing them to the row.

        The read path used to persist these as a side effect of serializing —
        that is how a ticket with no instance came to have a stage key at all.
        A serializer wants the derived answer; the column is only authoritative
        once something has actually run (lg-workflow-integrity-606).
        """
        instance = self.get_workflow_instance(ticket.id)
        _, stages = self._resolve_stages(ticket)
        if instance is None or not stages:
            # No instance means no cursor, and inventing one is worse than
            # reporting none: a derived key from the workspace template is not
            # necessarily a key this ticket's own workflow has. Doing that fed
            # callers `triage` for a ticket whose workflow had no such stage,
            # and `start_stage` rejected it — a read that answers plausibly and
            # wrongly is the failure this milestone is about.
            return ticket.workflow_stage_key, ticket.workflow_stage_status
        derived = derive_workflow(ticket, instance, stages)
        return derived.current_key, derived.current_status

    def build_stage_views(self, ticket: Ticket) -> list[WorkflowStageView]:
        """Ensure an instance, reconcile, persist, and return the views.

        For callers that are changing something. A read wants
        `stage_views_for_read`.
        """
        instance, _ = self.ensure_workflow_instance(ticket, commit=True)
        _, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            return []
        views = build_stage_views(ticket, instance, stages, owns_state=self._owns_state(ticket))
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        return views

    def start_ticket(self, ticket: Ticket) -> Ticket:
        # Every caller is an orchestration starting a backlog ticket: a run
        # opening, a claim turning into a run, a stage dispatch, a gate parking.
        # This said "human", so every child a parent's run or the autopilot
        # started read as a person's doing (lg-milestone-that-2196's siblings).
        # Who started the orchestration is on its OrchestrationRunStarted.
        choose(self.session, ticket, TicketState.IN_PROGRESS, actor="orchestrator")
        ticket.updated_at = datetime.now(timezone.utc)
        self.session.add(ticket)
        self.session.commit()
        return ticket
