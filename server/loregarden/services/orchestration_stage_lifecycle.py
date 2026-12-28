"""Moving a ticket's stage cursor: advance, route, finish the workflow, open a human gate.

Part of `OrchestrationService`; starting an agent run on a stage is
`orchestration_run_start`.
"""

from __future__ import annotations

from loregarden.core.event_bus import event_bus
from loregarden.core.state_machine import StateMachine
from loregarden.core.workflow_loader import stage_display_name
from loregarden.models.domain import (
    EventType,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.artifact_service import record_blocking_issue
from loregarden.services.exit_actions import resolve_exit_actions
from loregarden.services.gates.gate_approvals import (
    create_workflow_gate_approval,
)
from loregarden.services.gates.gate_dispatch_check import refuse_unchecked_gate
from loregarden.services.landing import land_before_done
from loregarden.services.orchestration_workflow import WorkflowInstanceMixin
from loregarden.services.studio_routing import (
    find_terminal_stage,
    is_agentless_stage,
    is_terminal_stage,
    resolve_stage_execution,
)
from loregarden.services.tickets.ticket_state_service import STARTABLE_STATES
from loregarden.services.unresolved_ledger import visible_unresolved
from loregarden.services.workflow_state import (
    parse_stage_map,
    set_stage_status,
    settle_unreached_stages,
)
from sqlmodel import Session


def _blocking_issue_for_stage(
    session: Session, ticket: Ticket, stage_key: str, message: str
) -> str:
    return record_blocking_issue(session, ticket, run_id=None, stage_key=stage_key, message=message)


class StageLifecycleMixin(WorkflowInstanceMixin):
    """Advance, route, finalize and gate a ticket's stages."""

    def advance_stage(self, ticket: Ticket) -> Ticket:
        if ticket.state == TicketState.WONT_DO:
            raise ValueError("Cannot advance a won't-do ticket")
        self.ensure_workflow_instance(ticket, commit=True)
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")

        current = ticket.workflow_stage_key
        if ticket.workflow_stage_status in (StageStatus.RUNNING, StageStatus.AWAITING):
            raise ValueError("Current stage must complete before advancing")

        remaining = visible_unresolved(self.session, ticket, (), current_stage_key=current or "")
        if remaining:
            names = ", ".join(item.name for item in remaining)
            raise ValueError(
                "Cannot Advance while unresolved items remain: "
                f"{names}. Producer-clear them or waive them from the Rework paused card."
            )

        # Resolved before the current stage is marked done: marking the
        # *terminal* stage done derives `done` on the ticket (set_stage_status
        # reconciles), and the landing has to run before that — see
        # `_finish_workflow`.
        transitions = self._resolve_transitions(ticket)
        route = StateMachine.resolve_next_stage_key(stages, transitions, current, outcome="pass")
        if not route:
            if terminal := find_terminal_stage(stages):  # before any write; the check commits
                refuse_unchecked_gate(self.session, ticket, stage_key=terminal.key)
            return self._finish_workflow(ticket, instance, stages, current or "")

        if current and ticket.workflow_stage_status not in (
            StageStatus.DONE,
            StageStatus.WONT_DO,
        ):
            set_stage_status(ticket, instance, stages, current, StageStatus.DONE)

        if ticket.workflow_stage_status in (StageStatus.DONE, StageStatus.WONT_DO):
            ticket.blocking_issues = ""

        from loregarden.services.workflow_routing import apply_stage_route

        apply_stage_route(
            ticket,
            instance,
            stages,
            transitions,
            from_key=current,
            outcome="pass",
        )
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        event_bus.publish(
            self.session,
            EventType.STAGE_STARTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"stage_key": ticket.workflow_stage_key},
        )
        return ticket

    def route_workflow_stage(
        self,
        ticket: Ticket,
        *,
        from_stage_key: str,
        outcome: str = "reject",
        next_stage_key: str = "",
        next_agent: str = "",
        blocking_issues: str = "",
    ) -> Ticket:
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")
        if from_stage_key not in {stage.key for stage in stages}:
            raise ValueError(f"Unknown stage key: {from_stage_key}")

        from loregarden.services.workflow_routing import apply_stage_route

        transitions = self._resolve_transitions(ticket)
        short_blocking_issues = _blocking_issue_for_stage(
            self.session, ticket, from_stage_key, blocking_issues
        )
        apply_stage_route(
            ticket,
            instance,
            stages,
            transitions,
            from_key=from_stage_key,
            outcome=outcome,
            next_stage_key=next_stage_key,
            next_agent=next_agent,
            blocking_issues=short_blocking_issues,
        )
        ticket.revision += 1
        ticket.last_updated_by = "human"
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        self.session.refresh(ticket)
        return ticket

    def finalize_workflow(self, ticket: Ticket, *, force: bool = False) -> Ticket:
        """Mark the terminal done stage complete and close out the ticket.

        ``force`` skips only the "advance to the Done stage first" precondition —
        used to finish an aggregator parent that intentionally never ran its own
        stages (settle_unreached_stages below marks those still-PENDING stages
        WONT_DO). The terminal-state and RUNNING/AWAITING guards still apply.
        """
        self.ensure_workflow_instance(ticket, commit=True)
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")

        done_def = find_terminal_stage(stages)
        if not done_def:
            raise ValueError("Workflow has no done stage")

        if ticket.state in CLOSED_TICKET_STATES:
            raise ValueError(f"Ticket is already {ticket.state.value}")

        if ticket.workflow_stage_status in (StageStatus.RUNNING, StageStatus.AWAITING):
            raise ValueError("Current stage must complete before finishing the ticket")

        current = ticket.workflow_stage_key
        if (
            not force
            and current
            and current != done_def.key
            and ticket.workflow_stage_status
            not in (
                StageStatus.DONE,
                StageStatus.WONT_DO,
            )
        ):
            raise ValueError("Advance to the Done stage before completing the ticket")

        # Guarded when the workflow has no gate stage. Before the writes below:
        # the check commits what it decides, and would commit them with it.
        refuse_unchecked_gate(self.session, ticket, stage_key=done_def.key)
        settle_unreached_stages(ticket, instance, stages, terminal_key=done_def.key)
        ticket.workflow_stage_key = done_def.key
        return self._finish_workflow(ticket, instance, stages, done_def.key)

    def _finish_workflow(
        self,
        ticket: Ticket,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        stage_key: str,
    ) -> Ticket:
        """The workflow has no stage left. Land the work, then mark it done.

        Landing goes first, before the terminal stage is marked DONE: that mark
        reconciles and derives `done` on the ticket, and done → blocked is not
        a transition the state machine allows, so a failed landing has to
        block from here (768). A blocked landing leaves the terminal stage
        BLOCKED and the ticket blocked with the reason; nothing below runs.
        The first version hooked orchestration completion instead and found
        the ticket already done every time (lg-milestone-that-777).
        """
        # Landing is git work (merge, verification, the gates it reserves capacity for).
        # Whatever the caller staged is committed first, or its write lock is held
        # across all of it; a failed landing commits the same edits with its block.
        self.session.commit()
        if not land_before_done(self.session, ticket, instance, stages, stage_key=stage_key):
            self.session.add(ticket)
            self.session.add(instance)
            self.session.commit()
            return ticket
        # The stage's own status, from the map: `finalize_workflow` moves the
        # cursor here with `workflow_stage_status` still describing the stage it
        # left, so the ticket row cannot answer "is the terminal stage done?".
        if stage_key and parse_stage_map(instance, stages).get(stage_key) not in (
            StageStatus.DONE,
            StageStatus.WONT_DO,
        ):
            set_stage_status(ticket, instance, stages, stage_key, StageStatus.DONE)
        ticket.blocking_issues = ""
        self._reconcile_workflow(ticket, instance, stages)
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        event_bus.publish(
            self.session,
            EventType.STAGE_COMPLETED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"stage_key": stage_key, "final": True},
        )
        return ticket

    def enter_human_gate(
        self,
        ticket: Ticket,
        *,
        stage_key: str | None = None,
    ) -> Ticket:
        """Open a human approval gate for agentless workflow stages (e.g. approval)."""

        self.ensure_workflow_instance(ticket, commit=True)
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")

        target_key = stage_key or ticket.workflow_stage_key
        if not target_key:
            raise ValueError("No stage key for human gate")

        stage_def = next((s for s in stages if s.key == target_key), None)
        if not stage_def:
            raise ValueError(f"Unknown stage key: {target_key}")

        if is_terminal_stage(stage_def):
            self.finalize_workflow(ticket)
            return ticket

        self._assert_human_gate_allowed(ticket, stage_def, target_key)
        if parse_stage_map(instance, stages).get(target_key) == StageStatus.WONT_DO:
            raise ValueError(f"Stage '{target_key}' is marked won't do")
        # The approval first: a stage parked `awaiting` with nothing in the inbox
        # waits on a person nobody asked, and the reconcile timer reads between
        # commits. No unresolved actions means nothing to ask, so the stage is done.
        raised = self._ensure_exit_action_gate_approval(ticket, stage_def, target_key)
        status = StageStatus.AWAITING if raised else StageStatus.DONE
        self._park_ticket_at_gate(ticket, instance, stages, target_key, status)

        event_bus.publish(
            self.session,
            EventType.STAGE_STARTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"stage_key": target_key, "human_gate": True},
        )
        return ticket

    def _assert_human_gate_allowed(
        self, ticket: Ticket, stage_def: WorkflowStageDef, target_key: str
    ) -> None:
        agent_id, _ = resolve_stage_execution(ticket, stage_def)
        human_actions = resolve_exit_actions(stage_def, None).human_required_actions
        if (agent_id or not is_agentless_stage(stage_def)) and not human_actions:
            raise ValueError(f"Stage '{target_key}' is not a human approval gate")
        if ticket.workflow_stage_status in (StageStatus.RUNNING, StageStatus.AWAITING):
            if not (
                ticket.workflow_stage_status == StageStatus.AWAITING
                and target_key == ticket.workflow_stage_key
            ):
                raise ValueError("Current stage must complete before starting another")
        if ticket.state in CLOSED_TICKET_STATES:
            raise ValueError(f"Cannot open human gate for ticket in state: {ticket.state.value}")

    def _park_ticket_at_gate(
        self,
        ticket: Ticket,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        target_key: str,
        status: StageStatus,
    ) -> WorkflowInstance:
        # Opening the gate is a fresh attempt — drop any stale blocking message
        # left over from a prior failure (see the matching comment in
        # start_run for why this must be unconditional, not just BLOCKED/DONE).
        ticket.blocking_issues = ""
        if ticket.state in STARTABLE_STATES:
            self.start_ticket(ticket)
            self.session.refresh(ticket)
            instance = self.get_workflow_instance(ticket.id) or instance
        ticket.workflow_stage_key = target_key
        set_stage_status(ticket, instance, stages, target_key, status)
        ticket.blocking_issues = ""
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        return instance

    def _ensure_exit_action_gate_approval(
        self, ticket: Ticket, stage_def: WorkflowStageDef, target_key: str
    ) -> bool:
        """Whether a pending gate now asks a person about ``target_key``.

        `create_workflow_gate_approval` returns the stage's pending gate when
        one is already open, and None when no exit action is left to resolve.
        """
        human_actions = resolve_exit_actions(stage_def, None).human_required_actions
        template = self.get_template_for_ticket(ticket)
        stage_name = stage_display_name(template, target_key) if template else target_key
        created = create_workflow_gate_approval(
            self.session,
            ticket,
            target_key,
            stage_name,
            stage_def=stage_def,
            human_required_actions=human_actions,
        )
        return created is not None

    def finalize_stage(
        self,
        ticket: Ticket,
        stage_key: str,
        *,
        status: StageStatus,
        blocking_message: str = "",
    ) -> None:
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            return
        set_stage_status(ticket, instance, stages, stage_key, status)
        if status == StageStatus.BLOCKED and blocking_message:
            ticket.blocking_issues = blocking_message[:2000]
        elif status == StageStatus.DONE:
            ticket.blocking_issues = ""
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
