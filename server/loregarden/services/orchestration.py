import json
import logging
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from loregarden.agents.usage_absent import backstop_unknown_as_not_run
from loregarden.core.event_bus import event_bus
from loregarden.core.state_machine import StateMachine
from loregarden.core.workflow_loader import stage_display_name
from loregarden.models.domain import (
    WORKFLOW_WORK_ITEM_TYPES,
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    DispatchSurface,
    EventType,
    OrchestrationDriver,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    StudioAgent,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowStageView,
    WorkflowTemplate,
    Workspace,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.agent_group_runs import group_run_stamp
from loregarden.services.approval_answers import record_approval_answer
from loregarden.services.approval_ignore import ignore_approval
from loregarden.services.approval_resolution import (
    apply_gate_resolution,
    apply_park_resolution,
    refuse_rerunning_a_closed_ticket,
)
from loregarden.services.artifact_service import record_blocking_issue
from loregarden.services.block_classification import resolve_block_decision
from loregarden.services.classify_shadow import shadow_after_resolve
from loregarden.services.dependency_hold import refuse_held_dispatch
from loregarden.services.dispatch_guard import refuse_dispatch_under_terminal_parent
from loregarden.services.dispatch_key import commit_keyed_run, dispatch_key, replay_of
from loregarden.services.exit_action_approvals import ExitActionApprovalMixin
from loregarden.services.exit_actions import resolve_exit_actions
from loregarden.services.gates.gate_approvals import (
    create_workflow_gate_approval,
    gate_would_skip_work,
)
from loregarden.services.gates.gate_dispatch_check import refuse_unchecked_gate
from loregarden.services.integration_branch_health import refuse_closing_conflicted
from loregarden.services.landing import land_before_done
from loregarden.services.operator_questions import (
    refuse_unappliable_answer,
    resolve_operator_question,
)
from loregarden.services.orchestration_resume import resume_orchestration
from loregarden.services.provider_fallback import clear_tried
from loregarden.services.rework_feedback import reset_rework_budget
from loregarden.services.rework_pause import rework_pause_target
from loregarden.services.runs.run_completion import (
    complete_run_tail,
    settle_stage_after_failed_completion,
)
from loregarden.services.runs.run_errors import failure_reason
from loregarden.services.runs.run_failure import set_run_status
from loregarden.services.runs.run_finality import claim_completion, refuse_late_completion
from loregarden.services.runs.run_log_stream import bootstrap_run_log
from loregarden.services.runs.run_slot_release import release_execution_slot
from loregarden.services.stages.stage_dispatch_prep import (
    consume_dispatch_waiver,
    consume_next_agent_pin,
    consume_scope_reroute_pin,
    resolve_run_agent,
)
from loregarden.services.stages.stage_readiness import refuse_unready_dispatch
from loregarden.services.stages.stage_retry_budget import (
    DispatchOrigin,
    blocked_on_stage_retry_budget,
    clear_stage_dispatches,
    clear_stage_retry_block,
    commit_standalone_stage_dispatch,
    evaluate_standalone_stage_dispatch,
)
from loregarden.services.stages.stage_transient_retry import clear_transient_retries
from loregarden.services.stale_stage_cards import (
    close_stale_stage_cards,
    refuse_answering_a_stale_stage_card,
)
from loregarden.services.studio_routing import (
    find_terminal_stage,
    is_agentless_stage,
    is_terminal_stage,
    resolve_stage_execution,
    ticket_stage_definition,
)
from loregarden.services.tickets import ticket_manual_edit
from loregarden.services.tickets.ticket_rollup import (
    has_children,
    reconcile_ancestors,
    reconcile_parent,
)
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_publish_scheduler import refuse_closing_unpublished
from loregarden.services.unresolved_ledger import visible_unresolved
from loregarden.services.workflow_service import (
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
    set_stage_status,
    settle_unreached_stages,
    stage_views_readonly,
)
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


def _run_code() -> str:
    return f"run_{secrets.token_hex(3)}"


@dataclass(frozen=True)
class _RunTarget:
    """The stage a run is about to start on, once every precondition has held."""

    instance: WorkflowInstance
    stages: list[WorkflowStageDef]
    target_key: str
    stage_def: WorkflowStageDef
    stage_map: dict[str, StageStatus]


def _blocking_issue_for_stage(
    session: Session, ticket: Ticket, stage_key: str, message: str
) -> str:
    return record_blocking_issue(session, ticket, run_id=None, stage_key=stage_key, message=message)


#: An orchestration that still claims a lane. Children of anything else are
#: residue — `run_service.settle_orphaned_agent_runs` sweeps them, and
#: `start_run` refuses to create more (lg-workflow-integrity-688).
LIVE_ORCHESTRATION_STATUSES: tuple[OrchestrationRunStatus, ...] = (
    OrchestrationRunStatus.QUEUED,
    OrchestrationRunStatus.RUNNING,
)


def _reject_if_ticket_busy(ticket: Ticket, target_key: str) -> None:
    """Refuse to start when something is already in flight on this ticket.

    Re-entering the stage that is already RUNNING is the one exception —
    that is a parallel member or a re-dispatch of the same stage.

    A triage turn is deliberately not "something in flight" here. Baxter is
    the operator's conversation about a ticket, not a stage: it runs no
    stage and completes none, so nothing it does can advance or settle the
    work a stage run is starting. Blocking on it refused the operator's own
    ticket precisely when they were talking about it — including
    `loregarden_begin_external_stage`, which spawns no process at all and is
    only asking the control plane to record a checkout for a harness already
    running in someone's terminal. See `find_active_stage_run`, which draws
    the same line for the requeue path and for the same reason.
    """
    if ticket.workflow_stage_status in (StageStatus.RUNNING, StageStatus.AWAITING):
        if not (
            ticket.workflow_stage_status == StageStatus.RUNNING
            and target_key == ticket.workflow_stage_key
        ):
            raise ValueError("Current stage must complete before advancing")


class OrchestrationService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_workspace(self, slug: str) -> Workspace | None:
        return self.session.exec(select(Workspace).where(Workspace.slug == slug)).first()

    def get_ticket(self, ticket_id: str) -> Ticket | None:
        return self.session.get(Ticket, ticket_id)

    def get_template_for_ticket(self, ticket: Ticket) -> WorkflowTemplate | None:
        template, _ = resolve_ticket_stages(self.session, ticket)
        return template

    def get_workflow_instance(self, ticket_id: str) -> WorkflowInstance | None:
        return workflow_instance_for(self.session, ticket_id)

    def _resolve_stages(self, ticket: Ticket) -> tuple[WorkflowInstance | None, list]:
        instance = self.get_workflow_instance(ticket.id)
        _, stages = resolve_ticket_stages(self.session, ticket)
        return instance, stages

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
        template, stages = resolve_ticket_stages(self.session, ticket)
        if not template or not stages:
            template, stages = resolve_workspace_stages(self.session, ws)
        if not template or not stages:
            return None, False

        instance = self.get_workflow_instance(ticket.id)
        changed = False
        if not instance:
            if not ticket.workflow_stage_key:
                first_stage = min(stages, key=lambda s: s.order)
                ticket.workflow_stage_key = first_stage.key
                ticket.workflow_stage_status = StageStatus.PENDING
                changed = True
            instance = WorkflowInstance(
                ticket_id=ticket.id,
                template_id=template.id,
                template_version=template.version,
                current_stage_key=ticket.workflow_stage_key,
                stages_json=initial_stages_json(stages),
            )
            self.session.add(instance)
            changed = True
        elif instance.template_id != template.id:
            instance.template_id = template.id
            instance.template_version = template.version
            changed = True

        if changed:
            self._reconcile_workflow(ticket, instance, stages)
            self.session.add(ticket)
            self.session.add(instance)
            if commit:
                self.session.commit()
        return instance, changed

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
    ) -> dict[str, StageStatus]:
        """Every workflow reconcile in this service, with the owner decided once.

        A seam rather than a keyword at each call site: the rule is easy to
        state and was previously enforced nowhere, so a new call site should
        inherit it instead of remembering it.
        """
        return reconcile_workflow_state(
            ticket, instance, stages, persist=False, owns_state=self._owns_state(ticket)
        )

    def reconcile_ticket(self, ticket: Ticket, *, commit: bool = True) -> Ticket:
        instance, ensured = self.ensure_workflow_instance(ticket, commit=False)
        _, stages = self._resolve_stages(ticket)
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
        self._reconcile_workflow(ticket, instance, stages)
        # A read repairs a parent rather than merely declining to corrupt it.
        # The push-on-child-change hook and the startup sweep both leave windows
        # — a child created rather than moved, a server that has not restarted —
        # and this is the call every ticket read already passes through.
        if not self._owns_state(ticket):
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

    def update_ticket_manual(self, ticket: Ticket, body: UpdateTicketRequest) -> Ticket:
        """Apply a human's or an agent's direct edits. See `ticket_manual_edit`.

        A delegate rather than a re-export so every existing caller keeps
        working unchanged; the implementation moved out when this module hit its
        line cap (lg-workflow-integrity-449).
        """
        return ticket_manual_edit.update_ticket_manual(self, ticket, body)

    def refresh_stage_retry_budget(
        self, ticket: Ticket, stage_key: str, *, clear_dispatches: bool = True
    ) -> None:
        """Give a continued / human-reset stage a full dispatch budget again.

        The circuit breaker persists ``stage_dispatch`` artifacts across runs.
        Continuing a failed or blocked stage without wiping that counter makes
        the next start re-block immediately on the same exhausted budget.

        ``clear_dispatches=False`` clears the stale blocking state without
        touching the counter, for a caller that has to unblock a ticket the
        breaker did not block.
        """
        if not stage_key:
            return
        if clear_dispatches:
            clear_stage_dispatches(self.session, ticket.id, stage_key)
            # A human resetting the stage is resetting both counters. Leaving the
            # transient one spent would hand the re-run a stage that blocks on
            # the first server reload, which is the reset failing to reset.
            clear_transient_retries(self.session, ticket.id, stage_key)
            clear_tried(self.session, ticket.id, stage_key)
        if blocked_on_stage_retry_budget(self.session, ticket, stage_key):
            ticket.blocking_issues = ""
            clear_stage_retry_block(self.session, ticket.id, stage_key)
        if ticket.state == TicketState.BLOCKED and not ticket.state_locked:
            choose(self.session, ticket, TicketState.IN_PROGRESS, actor="human", emit=False)
            ticket.next_status = ""

    def _stage_start_clears_budget(
        self,
        ticket: Ticket,
        target_key: str,
        stage_map: dict[str, StageStatus],
    ) -> bool:
        """Whether `_prepare_stage_start` is about to hand this stage a fresh
        dispatch budget — a re-entry of a stage *this breaker* blocked.

        Read separately from the write so `start_run` can settle the retry
        budget before `_prepare_stage_start` mutates anything: the dispatch that
        clears the block is the first of the new budget, not a refusal.

        The same answer for an orchestrated start as for a standalone one. It
        was once unconditional for the orchestrated path, on the premise that
        reaching BLOCKED is a human act — but `loregarden_block_ticket` is
        granted to every agent and is not denied under orchestration, so an
        agent at its budget can block itself (`callbacks.block_ticket` sets
        ticket *and* stage BLOCKED) and restart orchestration to wipe the
        counter that was bounding it. Only the breaker's own block earns a
        reset, whoever asks for the start.
        """
        if ticket.state != TicketState.BLOCKED and stage_map.get(target_key) != StageStatus.BLOCKED:
            return False
        return blocked_on_stage_retry_budget(self.session, ticket, target_key)

    def _prepare_stage_start(
        self,
        ticket: Ticket,
        target_key: str,
        stage_map: dict[str, StageStatus],
        *,
        clear_budget: bool,
    ) -> None:
        """Clear stale blocking text and restore budget when re-entering a blocked stage.

        ``clear_budget`` is decided by the caller, *before* this runs: the
        blocking text is one of the inputs to that decision and the first thing
        this method erases.
        """
        # Starting a stage is a fresh attempt — drop any stale blocking message
        # left over from a prior failure. Without this, a stage that was left
        # PENDING (not BLOCKED) after an earlier failure elsewhere carries its
        # old blocking_issues text forward; the moment this run marks it
        # RUNNING, reconcile_workflow_state sees non-empty blocking_issues and
        # misreports the ticket as BLOCKED before anything has actually failed
        # in this attempt.
        ticket.blocking_issues = ""
        # Human Continue / Re-run of a blocked stage must restore a full
        # dispatch budget. Do not clear on ordinary in-loop starts — parallel
        # members and self-reroutes would wipe the counter the breaker just
        # recorded for this pass.
        if ticket.state == TicketState.BLOCKED or stage_map.get(target_key) == StageStatus.BLOCKED:
            # Only the breaker's own block earns a fresh counter, on every path.
            # A stage blocked for another reason — an interrupted run, a failing
            # gate, an agent's own `loregarden_block_ticket` — is still unblocked
            # here, but keeps its dispatch count: wiping it would make the
            # counter unable to accumulate across exactly the re-runs it exists
            # to bound. See `_stage_start_clears_budget` for why the orchestrated
            # path no longer resets unconditionally.
            self.refresh_stage_retry_budget(ticket, target_key, clear_dispatches=clear_budget)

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
        if ticket.state == TicketState.BACKLOG:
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

    def _resolve_run_target(self, ticket: Ticket, stage_key: str | None) -> _RunTarget:
        """Resolve the stage a run would start on, refusing if it may not start.

        The checks run in this order deliberately: an earlier guard shadows a
        later one, so the caller sees the first reason the run cannot start.
        """
        self.ensure_workflow_instance(ticket, commit=True)
        instance, stages = self._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")

        target_key = stage_key or ticket.workflow_stage_key
        if not target_key:
            target_key = StateMachine.next_stage_key(stages, "")
            if not target_key:
                raise ValueError("Workflow has no stages")

        _reject_if_ticket_busy(ticket, target_key)

        stage_def = next((s for s in stages if s.key == target_key), None)
        if not stage_def:
            raise ValueError(f"Unknown stage key: {target_key}")

        stage_map = parse_stage_map(instance, stages)
        if stage_map.get(target_key) == StageStatus.WONT_DO:
            raise ValueError(f"Stage '{target_key}' is marked won't do")

        return _RunTarget(
            instance=instance,
            stages=stages,
            target_key=target_key,
            stage_def=stage_def,
            stage_map=stage_map,
        )

    def start_run(
        self,
        ticket: Ticket,
        *,
        stage_key: str | None = None,
        orchestration_run_id: str | None = None,
        agent_id: str | None = None,
        skill_name: str | None = None,
        auto_approve: bool = False,
        timeout_override_seconds: int | None = None,
        force: bool = False,
        dispatch_surface: DispatchSurface = DispatchSurface.HTTP,
        dispatch_lane: str = "",
        group_stage_keys: Sequence[str] = (),
    ) -> AgentRun:
        template = self.get_template_for_ticket(ticket)
        if not template:
            raise ValueError("No workflow template for ticket workspace")

        target = self._resolve_run_target(ticket, stage_key)
        instance = target.instance
        target_key = target.target_key
        # Raises before any write when the keys are not a run of the target's group.
        group_key, covered_json = group_run_stamp(target.stages, target.stage_def, group_stage_keys)

        # Every refusal is settled before a single write. `_prepare_stage_start`
        # clears blocking text and can flip the ticket to IN_PROGRESS, and a
        # guard that raised after it returned a 409 having already erased the
        # operator's blocking diagnosis and left the ticket started.
        if ticket.state in CLOSED_TICKET_STATES:
            raise ValueError(f"Cannot start run for ticket in state: {ticket.state.value}")

        # A replay of a dispatch whose run is still in flight gets that run back,
        # before anything is charged or written (`dispatch_key`).
        # The agent is resolved here, first: the key names it, and
        # `resolve_run_agent` raises on a stage that resolves no agent, which
        # must happen before the stage is charged a dispatch it never spent.
        # Nothing below touches `next_agent` before the pins are consumed, so
        # this is the agent that runs.
        chosen_agent, chosen_skill = resolve_run_agent(
            ticket, target.stage_def, agent_id=agent_id, skill_name=skill_name
        )
        shadow_after_resolve(ticket, target.stage_def, chosen_agent)
        key = dispatch_key(
            self.session,
            ticket,
            orchestration_run_id=orchestration_run_id,
            stage_key=target_key,
            agent_id=chosen_agent,
            skill_name=chosen_skill,
            lane=dispatch_lane,
        )
        if (replayed := replay_of(self.session, ticket, key, surface=dispatch_surface)) is not None:
            return replayed

        parent = refuse_dispatch_under_terminal_parent(
            self.session,
            ticket,
            stage_key=stage_key,
            orchestration_run_id=orchestration_run_id,
            live_statuses=LIVE_ORCHESTRATION_STATUSES,
        )
        refuse_held_dispatch(self.session, ticket, stage_key=target_key)
        refuse_unready_dispatch(self.session, ticket, target.stage_def)
        refuse_unchecked_gate(
            self.session, ticket, stage_key=target_key, orchestration_run_id=orchestration_run_id
        )

        # Read before `_prepare_stage_start`, which erases the blocking text this
        # decision is partly read from.
        budget_reset_pending = self._stage_start_clears_budget(ticket, target_key, target.stage_map)

        # Charge the dispatch counter unless somebody already charged this pass.
        # Exactly one caller does: the builtin autopilot loop, which runs
        # `enforce_stage_retry_budget` before it reaches here — recording again
        # for one of its passes would cost every pass two attempts and halve the
        # budget.
        #
        # The test used to be "does this run have an orchestration run at all",
        # and every other driver opens one. So a stage driven over MCP by a
        # terminal agent (`OrchestrationDriver.EXTERNAL_MCP`) was neither checked
        # nor counted, on any path: 165 of 194 such runs measured since August
        # landed on tickets with no dispatch marker at all, and one stage ran 12
        # times against a budget that read zero. The breaker has never once
        # fired in the life of this database, and this is the larger half of why.
        decision = None
        if parent is None or parent.driver is not OrchestrationDriver.BUILTIN_AUTOPILOT:
            decision = evaluate_standalone_stage_dispatch(
                self.session,
                ticket,
                target_key,
                stage_already_running=target.stage_map.get(target_key) == StageStatus.RUNNING,
                force=force,
                # `_prepare_stage_start` below may hand this stage a fresh
                # budget. When it will, this dispatch is the first of that new
                # budget rather than one refused against the old one.
                budget_reset_pending=budget_reset_pending,
            )

        self._prepare_stage_start(
            ticket,
            target_key,
            target.stage_map,
            clear_budget=budget_reset_pending,
        )

        # After the reset, so a cleared counter is refilled by this dispatch.
        if decision is not None:
            commit_standalone_stage_dispatch(
                self.session,
                ticket.id,
                target_key,
                decision,
                origin=DispatchOrigin(
                    surface=dispatch_surface,
                    agent_id=chosen_agent,
                ),
            )

        if ticket.state == TicketState.BACKLOG:
            self.start_ticket(ticket)
            self.session.refresh(ticket)
            instance = self.get_workflow_instance(ticket.id) or instance

        consume_scope_reroute_pin(ticket, chosen_agent)
        consume_next_agent_pin(ticket, chosen_agent)
        waiver_approval_id = consume_dispatch_waiver(ticket, target_key)

        ticket.workflow_stage_key = target_key
        if target.stage_map.get(target_key) != StageStatus.RUNNING:
            set_stage_status(ticket, instance, target.stages, target_key, StageStatus.RUNNING)
        self.session.add(ticket)
        self.session.add(instance)
        if parent is not None:
            # The orchestration names the stage it is running, in the same commit
            # as the run. Nothing on the builtin path wrote it, so a run read as
            # sitting on the stage it began on for its whole life
            # (lg-workflow-integrity-3072).
            parent.current_stage_key = target_key
            self.session.add(parent)
        # Not committed here: the stage reads RUNNING in the same commit that
        # writes its run (`commit_keyed_run` below). Committed apart, anything
        # raising in between left a stage running with no run behind it
        # (lg-tickets-reach-2975).

        # Pin the agent-definition version this run executes under, for
        # reproducibility (which definition produced this run's behavior).
        agent_row = self.session.exec(
            select(StudioAgent).where(StudioAgent.slug == chosen_agent)
        ).first()

        run = AgentRun(
            run_code=_run_code(),
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            orchestration_run_id=orchestration_run_id,
            agent_id=chosen_agent,
            agent_version=agent_row.version if agent_row else None,
            skill_name=chosen_skill,
            stage_key=target_key,
            status=RunStatus.RUNNING,
            auto_approve=auto_approve,
            timeout_override_seconds=timeout_override_seconds,
            dispatch_waiver_approval_id=waiver_approval_id,
            dispatch_key=key,
            started_at=datetime.now(timezone.utc),
            agent_group_key=group_key,
            covered_stage_keys_json=covered_json,
        )
        self.session.add(run)
        if (
            kept := commit_keyed_run(self.session, ticket, run, surface=dispatch_surface)
        ) is not run:
            return kept  # another dispatch of this lane committed first
        self.session.refresh(run)
        close_stale_stage_cards(
            self.session, ticket, target_key, why="Closed when the stage was dispatched again"
        )

        event_bus.publish(
            self.session,
            EventType.AGENT_RUN_STARTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            run_id=run.id,
            payload={"agent_id": chosen_agent, "stage_key": target_key},
        )
        bootstrap_run_log(run)
        return run

    def complete_run(
        self,
        run: AgentRun,
        *,
        status: RunStatus,
        stdout: str = "",
        stderr: str = "",
        artifacts: list[dict] | None = None,
        advance_workflow: bool = True,
    ) -> AgentRun:
        stored = self.session.get(AgentRun, run.id)
        if not stored:
            return run
        # A group run's step moves under `complete_stage`, possibly in another
        # process (the agent's own MCP call); settle the step it is on now.
        # Without autoflush: a caller's unflushed edit (its status) must reach the
        # completion guard below unwritten, or the guard refuses this completion.
        with self.session.no_autoflush:
            self.session.refresh(stored, attribute_names=["stage_key"])
        run = stored
        if not claim_completion(self.session, run.id, status):
            return refuse_late_completion(self.session, run, status=status)
        run.stdout = stdout
        # A failure with nothing written against it is indistinguishable from a
        # failure nobody looked at. `failure_reason` never returns "", so the
        # stage that blocks on this has something to say — see its docstring for
        # the 19 runs that had nothing.
        if status is RunStatus.FAILED:
            recovered = failure_reason(stderr=stderr, stdout=stdout)
            if recovered != stderr:
                logger.warning(
                    "Run %s failed with an empty stderr; recorded the recovered reason instead",
                    run.run_code,
                )
            run.stderr = recovered
        else:
            run.stderr = stderr
        backstop_unknown_as_not_run(self.session, run, status=status)
        set_run_status(run, status, failure_text=run.stderr)
        run.finished_at = datetime.now(timezone.utc)
        self.session.add(run)
        self.session.commit()

        # The run's terminal status is durable as of the commit above; everything
        # below needs the ticket. That split is what stranded a stage once: the run
        # reached FAILED, loading the ticket then raised, and the stage stayed
        # RUNNING with nothing alive behind it — invisible to the reaper, which only
        # looks at in-flight runs. So a failure here is logged and left for
        # `settle_stranded_stages` rather than escaping into the executor. It is not
        # recoverable in-process: a ticket whose row will not load cannot be settled
        # through the ORM at all.
        try:
            return complete_run_tail(
                self,
                run,
                status=status,
                stdout=stdout,
                stderr=stderr,
                artifacts=artifacts,
                advance_workflow=advance_workflow,
            )
        except Exception as exc:
            self.session.rollback()
            logger.exception(
                "Run %s recorded as %s but completing it raised; attempting to settle "
                "its stage directly",
                run.id,
                status.value,
            )
            settle_stage_after_failed_completion(self, run, exc)
            return run
        finally:
            # The run is terminal either way, so the slot it held is free either
            # way. In the tail it was reachable only when nothing above it
            # failed, and every leaked slot took a lane off the board for good.
            release_execution_slot(self, run)

    def sign_off_gate_approval(self, approval: Approval) -> None:
        """Approve a workflow gate on the orchestrator's authority.

        Lives here rather than in ``run_completion`` only because ``ApprovalService``
        is defined in this module; importing it there would close a cycle.
        """
        ApprovalService(self.session).resolve(approval.id, approved=True)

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


#: Approval kinds whose resolution moves the workflow, and so may name a stage to
#: route to. A rework pause asks the same question a gate does — accept this
#: stage, or send the work back and where to — so it resolves the same way.
#:
#: Human-required exit-action gates and rework pauses are never auto-resolved
#: under ``auto_approve`` (AC-6); design-plan sign-off is the only permitted
#: unattended path, and it lives in ``subtree_auto_run.resolve_gate_if_permitted``.
_ROUTABLE_APPROVAL_KINDS = frozenset({ApprovalKind.WORKFLOW_GATE, ApprovalKind.REWORK_PAUSE})


class ApprovalService(ExitActionApprovalMixin):
    def __init__(self, session: Session) -> None:
        self.session = session
        self.orchestration = OrchestrationService(session)

    def resolve(
        self,
        approval_id: str,
        *,
        approved: bool,
        answers: dict[str, str | list[str]] | None = None,
        response_text: str = "",
        always_allow: bool = False,
        allow_for_ticket: bool = False,
        allow_for_stage: bool = False,
        route_to_stage_key: str = "",
        resolved_by: str = "",
        response_extra: Mapping[str, Any] | None = None,
    ) -> Approval:
        """Approve or reject a pending item.

        ``resolved_by`` names who answered when it was not a person in the inbox,
        and ``response_extra`` is merged into ``response_json`` in the same commit
        as the status, so an answer is never stored without its attribution.
        """
        approval = self.session.get(Approval, approval_id)
        if not approval:
            raise ValueError("Approval not found")
        if approval.status != ApprovalStatus.PENDING:
            raise ValueError("Approval already resolved")
        refuse_rerunning_a_closed_ticket(self.session, approval)
        refuse_answering_a_stale_stage_card(self.session, approval)
        # Approve and reject both close it; neither may lose unpublished work,
        # nor hide a conflict that still stops the tree.
        refuse_closing_unpublished(self.session, approval)
        refuse_closing_conflicted(self.session, approval)

        if approved:
            # Work nobody did is the first refusal; then what the gate's own
            # actions permit (an empty or unreadable gate permits nothing).
            self._refuse_gate_that_skips_work(approval, approved=approved)
            self._reject_unsupported_approve(approval)
        refuse_unappliable_answer(
            self.session, approval, approved=approved, answers=answers, response_text=response_text
        )

        rework_route_key = route_to_stage_key.strip()
        if rework_route_key:
            self._validate_rework_route(approval, rework_route_key)

        if approved:
            record_approval_answer(
                self.session,
                approval,
                answers=answers,
                response_text=response_text,
                always_allow=always_allow,
                allow_for_ticket=allow_for_ticket,
                allow_for_stage=allow_for_stage,
            )

        approval.status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        approval.resolved_at = datetime.now(timezone.utc)
        approval.resolved_by = resolved_by
        if response_extra:
            approval.response_json = json.dumps(
                {**json.loads(approval.response_json or "{}"), **response_extra}
            )
        self.session.add(approval)
        self.session.commit()

        ticket = self.session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
        if ticket:
            self._apply_ticket_resolution(
                ticket,
                approval,
                approved=approved,
                rework_route_key=rework_route_key,
                response_text=response_text,
            )

        event_bus.publish(
            self.session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=approval.workspace_id,
            ticket_id=approval.ticket_id,
            payload={"approval_id": approval.id, "approved": approved},
        )
        return approval

    def ignore(self, approval_id: str, *, reason: str) -> Approval:
        """Close a pending approval without deciding it; see `approval_ignore`."""
        approval = self.session.get(Approval, approval_id)
        if approval is not None and approval.status is ApprovalStatus.PENDING:
            refuse_closing_unpublished(self.session, approval)
            refuse_closing_conflicted(self.session, approval)
        return ignore_approval(
            self.session,
            approval_id,
            reason=reason,
            decline_stage=lambda ticket, approval, text: self._apply_ticket_resolution(
                ticket, approval, approved=False, rework_route_key="", response_text=text
            ),
        )

    def _validate_rework_route(self, approval: Approval, rework_route_key: str) -> None:
        """Validate an explicit stage override up front so a bad target can't
        leave the approval resolved with the ticket never rerouted. Used both
        for approve-with-rework (send a passing gate back for formalization)
        and reject-with-explicit-target (override the template's default
        reject route/previous-stage fallback with an operator's choice)."""
        if approval.kind not in _ROUTABLE_APPROVAL_KINDS:
            raise ValueError(
                "route_to_stage_key only applies to workflow-gate sign-offs and rework pauses"
            )
        gate_ticket = self.session.get(Ticket, approval.ticket_id)
        _, gate_stages = (
            self.orchestration._resolve_stages(gate_ticket) if gate_ticket else (None, [])
        )
        if not gate_stages or rework_route_key not in {s.key for s in gate_stages}:
            raise ValueError(f"Unknown rework stage key: {rework_route_key}")
        if not StateMachine.is_upstream_route(gate_stages, approval.stage_key, rework_route_key):
            raise ValueError(
                f"Rework stage '{rework_route_key}' must come before "
                f"gate stage '{approval.stage_key}'"
            )

    def _settle_rework_pause(self, ticket: Ticket, approval: Approval, *, approved: bool) -> None:
        """Give a resolved rework pause its loop budget back.

        The cap counts reroutes to one target stage and does not forget them, so
        a pause resolved without this buys exactly one more round before the
        identical cap fires again — the operator is asked the same question after
        every round, which is noise rather than a safeguard. Resolving the pause
        *is* the deliberate decision the budget persists to require, on both
        answers: approving says the loop is over, rejecting says it may have one
        more real go.

        A reset marker, not a deletion — the feedback rows are what the re-run
        agent reads (`services.rework_feedback`).
        """
        target_stage = rework_pause_target(approval.tool_input_json)
        if not target_stage:
            return
        verdict = "accepted the stage" if approved else "sent the work back"
        forgiven = reset_rework_budget(
            self.session,
            ticket,
            target_stage=target_stage,
            reason=(
                f"Rework pause on '{approval.stage_key}' resolved by a person who "
                f"{verdict} (approval {approval.id})."
            ),
        )
        # Said out loud because it changes what the cap will do next: the counter
        # a reader might go looking for is now zero on purpose.
        logger.info(
            "Rework pause on %s resolved (%s); '%s' loop budget reset, forgiving %d round(s)",
            ticket.external_id,
            verdict,
            target_stage,
            forgiven,
        )

    def _refuse_gate_that_skips_work(self, approval: Approval, *, approved: bool) -> None:
        """Approving a gate must not stand in for the stage's own agent run."""
        if not (approved and approval.kind is ApprovalKind.WORKFLOW_GATE and approval.ticket_id):
            return
        ticket = self.session.get(Ticket, approval.ticket_id)
        stage = (
            ticket_stage_definition(self.session, ticket, approval.stage_key) if ticket else None
        )
        if ticket is None or stage is None:
            return
        reason = gate_would_skip_work(self.session, ticket, stage)
        if reason:
            raise ValueError(reason)

    def _apply_ticket_resolution(
        self,
        ticket: Ticket,
        approval: Approval,
        *,
        approved: bool,
        rework_route_key: str,
        response_text: str,
    ) -> None:
        """Send a resolved approval to the handler for its kind.

        The routable kinds — a gate, and the rework pause that asks a gate's
        question — accept the stage and may name a stage to route back to. A park
        asks the opposite question, about whether the stage should start at all,
        and answering yes must *run* it rather than complete it. CLI permissions
        and questions reach a waiting agent instead and move no stage here.
        """
        if approval.kind in _ROUTABLE_APPROVAL_KINDS:
            self._apply_gate_resolution(
                ticket,
                approval,
                approved=approved,
                rework_route_key=rework_route_key,
                response_text=response_text,
            )
        elif approval.kind == ApprovalKind.STAGE_PARK:
            self._apply_park_resolution(
                ticket,
                approval,
                approved=approved,
                response_text=response_text,
            )
        elif approval.kind == ApprovalKind.BLOCK_DECISION:
            self._apply_block_decision(
                ticket, approval, approved=approved, response_text=response_text
            )
        elif approval.kind == ApprovalKind.OPERATOR_QUESTION and resolve_operator_question(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            response_text=response_text,
        ):
            self._resume_orchestration(ticket)

    def _apply_block_decision(
        self, ticket: Ticket, approval: Approval, *, approved: bool, response_text: str
    ) -> None:
        """A person answered a decision block (749): the policy lives beside the
        classifier; this only resumes the run afterwards, as a gate would."""
        if resolve_block_decision(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            response_text=response_text,
        ):
            self._resume_orchestration(ticket)

    def _apply_park_resolution(
        self,
        ticket: Ticket,
        approval: Approval,
        *,
        approved: bool,
        response_text: str,
    ) -> None:
        if apply_park_resolution(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            response_text=response_text,
        ):
            self._resume_orchestration(ticket)

    def _apply_gate_resolution(
        self,
        ticket: Ticket,
        approval: Approval,
        *,
        approved: bool,
        rework_route_key: str,
        response_text: str,
        resume: bool = True,
    ) -> None:
        resume_now = apply_gate_resolution(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            rework_route_key=rework_route_key,
            response_text=response_text,
            settle_rework_pause=lambda t, a: self._settle_rework_pause(t, a, approved=approved),
        )
        if resume_now and resume:
            self._resume_orchestration(ticket)

    def _resume_orchestration(self, ticket: Ticket, *, carry_driver: bool = False) -> None:
        """Carry on after an approval, rather than waiting to be told.

        Approving a gate leaves the ticket pointing at a stage ready to run, so
        asking the operator to then press Run is a second decision carrying no
        information beyond the first. Both approval shapes resume: a plain
        approval and an approve-with-rework reroute.

        A rejection deliberately does not. It means more work is needed, and the
        operator may want to add guidance — or steer the stage once it starts —
        before anything spends tokens on the rework. See `resume_orchestration`
        for what is carried over.
        """
        resume_orchestration(self.session, ticket, carry_driver=carry_driver)

    def list_pending(self) -> list[Approval]:
        return list(
            self.session.exec(
                select(Approval).where(Approval.status == ApprovalStatus.PENDING)
            ).all()
        )
