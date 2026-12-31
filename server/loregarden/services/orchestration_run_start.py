"""Starting an agent run on a ticket's stage: every refusal first, then the run row.

Part of `OrchestrationService`, with the stage retry budget a start charges or
refills. Completing the run is `OrchestrationService.complete_run`.
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from loregarden.core.state_machine import StateMachine
from loregarden.models.domain import (
    AgentRun,
    DispatchSurface,
    OrchestrationDriver,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    StudioAgent,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.agent_group_runs import group_run_stamp
from loregarden.services.agent_rules.checks import give_checks
from loregarden.services.classify_shadow import shadow_after_resolve
from loregarden.services.dependency_hold import refuse_held_dispatch
from loregarden.services.dispatch_guard import refuse_dispatch_under_terminal_parent
from loregarden.services.dispatch_key import commit_keyed_run, dispatch_key, replay_of
from loregarden.services.gates.gate_dispatch_check import refuse_unchecked_gate
from loregarden.services.orchestration_workflow import WorkflowInstanceMixin
from loregarden.services.provider_fallback import clear_tried
from loregarden.services.runs.run_log_stream import bootstrap_run_log
from loregarden.services.stages.branch_owner import announce_run_started, branch_owner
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
)
from loregarden.services.tickets.ticket_state_service import STARTABLE_STATES, choose
from loregarden.services.workflow_state import (
    parse_stage_map,
    set_stage_status,
)
from sqlmodel import select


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


class RunStartMixin(WorkflowInstanceMixin):
    """Resolve, guard and start an agent run on a stage."""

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
        routed = resolve_run_agent(
            ticket,
            target.stage_def,
            agent_id=agent_id,
            skill_name=skill_name,
            branch=None if agent_id else branch_owner(self.session, ticket, target.stage_def),
        )
        chosen_agent, chosen_skill = routed.agent_id, routed.skill_name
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

        if ticket.state in STARTABLE_STATES:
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
            kept := commit_keyed_run(
                self.session, ticket, run, surface=dispatch_surface, record_with=give_checks
            )
        ) is not run:
            return kept  # another dispatch of this lane committed first
        self.session.refresh(run)
        close_stale_stage_cards(
            self.session, ticket, target_key, why="Closed when the stage was dispatched again"
        )

        announce_run_started(self.session, ticket, run, routed.by_branch)
        bootstrap_run_log(run)
        return run
